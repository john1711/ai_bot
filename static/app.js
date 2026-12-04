const $ = (s) => document.querySelector(s);
const el = (tag, cls, html) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (html !== undefined) n.innerHTML = html;
  return n;
};
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const TOOL_META = {
  web_search:       { icon: "🔎", label: "Searching the web", arg: "query" },
  fetch_webpage:    { icon: "🌐", label: "Reading page",      arg: "url" },
  search_wikipedia: { icon: "📚", label: "Wikipedia",         arg: "query" },
  get_weather:      { icon: "🌤️", label: "Weather",           arg: "location" },
  calculator:       { icon: "🧮", label: "Calculating",       arg: "expression" },
  get_current_time: { icon: "🕒", label: "Checking time",     arg: "timezone" },
  save_note:        { icon: "💾", label: "Saving to memory",  arg: "title" },
  read_notes:       { icon: "🧠", label: "Recalling memory",  arg: "query" },
  delete_note:      { icon: "🗑️", label: "Deleting note",     arg: "title" },
  search_document:  { icon: "📑", label: "Searching document", fmt: (a) => `"${a.query || ""}" in ${fileName(a.file_id)}` },
  read_document:    { icon: "📄", label: "Reading document",   fmt: (a) => `${fileName(a.file_id)} · from character ${(a.offset || 0).toLocaleString()}` },
};
const fileName = (id) => state.fileNames[id] || "document";
const meta = (name) => TOOL_META[name] || { icon: "🛠️", label: name, arg: null };

const state = {
  sessionId: null, busy: false, controller: null, botName: "Ruth", conversations: [], loadToken: 0,
  voice: "idle",    // voice input: idle | recording | transcribing
  pending: [],      // attachments in the composer: {key, name, size, ext, status, id, error}
  fileNames: {},    // file_id -> name, for tool card labels
  upload: { extensions: [".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".md", ".csv"], max_mb: 20 },
};
function defaultPrompt(attachments) {
  const kinds = new Set(attachments.map((a) => a.kind || "document"));
  if (kinds.size === 1 && kinds.has("image")) return "Please describe the attached image(s).";
  if (kinds.size === 1) return "Please summarize the attached document(s).";
  return "Please review the attached files.";
}
const imageUrl = (f) => f.preview || `/api/files/${f.id}/content`;
const ID_RE = /^[a-f0-9]{32}$/;

marked.setOptions({ gfm: true, breaks: true });

/* ---------------- theme ---------------- */
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("theme", t); } catch {}
}
try { const saved = localStorage.getItem("theme"); if (saved) setTheme(saved); } catch {}
$("#themeToggle").onclick = () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
$("#menuBtn").onclick = () => $("#sidebar").classList.toggle("open");

/* ---------------- config ---------------- */
async function loadConfig() {
  try {
    const cfg = await (await fetch("/api/config")).json();
    state.botName = cfg.name;
    $("#botName").textContent = cfg.name;
    $("#topTitle").textContent = cfg.name;
    document.title = `${cfg.name} Agent`;
    $("#input").placeholder = `Message ${cfg.name}…  (Shift+Enter for a new line)`;
    $("#modelBadge").textContent = cfg.model;
    $("#keyBanner").classList.toggle("hidden", cfg.key_configured);
    $("#toolCount").textContent = `· ${cfg.tools.length}`;
    if (cfg.upload) state.upload = cfg.upload;
    if (cfg.tts) initVoices(cfg.tts);
    $("#fileInput").accept = state.upload.extensions.join(",");
    $("#toolList").innerHTML = cfg.tools.map((t) =>
      `<li><span class="ti">${meta(t.name).icon}</span><div><div class="tn">${esc(t.name)}</div><div class="td">${esc(t.description)}</div></div></li>`
    ).join("");
  } catch (e) { console.error(e); }
}

/* ---------------- rendering ---------------- */
function renderMarkdown(target, text, streaming) {
  target.innerHTML = DOMPurify.sanitize(marked.parse(text));
  target.querySelectorAll("a").forEach((a) => { a.target = "_blank"; a.rel = "noopener noreferrer"; });
  if (!streaming) {
    target.querySelectorAll("pre code").forEach((c) => {
      hljs.highlightElement(c);
      const btn = el("button", "copy-code", "Copy");
      btn.onclick = () => copy(c.innerText, btn);
      c.parentElement.appendChild(btn);
    });
  }
  target.classList.toggle("cursor", !!streaming);
}

function copy(text, btn) {
  navigator.clipboard.writeText(text).then(() => {
    const old = btn.textContent; btn.textContent = "Copied"; setTimeout(() => (btn.textContent = old), 1200);
  });
}

function pretty(s) {
  try { return JSON.stringify(JSON.parse(s), null, 2); } catch { return s; }
}

const chat = $("#chat");
const nearBottom = () => chat.scrollHeight - chat.scrollTop - chat.clientHeight < 120;
const scrollDown = (force) => { if (force || nearBottom()) chat.scrollTop = chat.scrollHeight; };

function addUser(text, attachments = []) {
  const m = el("div", "msg user");
  const images = attachments.filter((a) => a.kind === "image");
  const docs = attachments.filter((a) => a.kind !== "image");
  if (images.length) {
    const grid = m.appendChild(el("div", `msg-images${images.length > 1 ? " multi" : ""}`));
    for (const a of images) {
      const img = el("img");
      img.src = imageUrl(a);
      img.alt = a.name;
      img.title = a.name;
      img.loading = "lazy";
      img.onload = () => scrollDown();
      img.onclick = () => openLightbox(img.src, a.name);
      grid.appendChild(img);
    }
  }
  if (docs.length) {
    const files = m.appendChild(el("div", "msg-files"));
    for (const a of docs) {
      state.fileNames[a.id] = a.name;
      files.appendChild(chipEl(a, describeFile(a)));
    }
  }
  m.appendChild(el("div", "bubble")).textContent = text;
  $("#messages").appendChild(m);
  scrollDown(true);
}

function addBot() {
  const m = el("div", "msg bot");
  m.appendChild(el("div", "avatar", `<img src="kid.svg" alt="Ruth" />`));
  const body = m.appendChild(el("div", "body"));
  $("#messages").appendChild(m);
  const thinking = el("div", "thinking", `<span class="dots"><i></i><i></i><i></i></span><span>Thinking…</span>`);
  body.appendChild(thinking);
  return { msg: m, body, thinking, seg: null, segText: "", fullText: "", tools: {}, raf: 0 };
}

function toolCard(v, ev) {
  const m = meta(ev.name);
  let args = {};
  try { args = JSON.parse(ev.arguments || "{}"); } catch {}
  const argText = m.fmt ? m.fmt(args) : m.arg && args[m.arg] ? args[m.arg] : Object.values(args).join(", ");
  const d = el("details", "tool running");
  d.innerHTML = `
    <summary>
      <span class="t-icon">${m.icon}</span>
      <span class="t-label">${esc(m.label)}</span>
      <span class="t-arg">${esc(argText)}</span>
      <span class="t-status"><span class="spinner"></span><span class="s-text">running</span>
        <svg class="chev" viewBox="0 0 24 24" width="14" height="14"><path d="M9 6l6 6-6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
      </span>
    </summary>
    <div class="tool-body">
      <div class="lbl">Input</div><pre>${esc(pretty(ev.arguments || "{}"))}</pre>
      <div class="lbl out-lbl hidden">Output</div><pre class="out hidden"></pre>
    </div>`;
  v.body.insertBefore(d, v.thinking.isConnected ? v.thinking : null);
  v.tools[ev.id] = d;
}

function handle(v, ev) {
  switch (ev.type) {
    case "session":
      state.sessionId = ev.session_id;
      setHash(ev.session_id);
      if (!state.conversations.some((c) => c.id === ev.session_id)) {
        state.conversations.unshift({ id: ev.session_id, title: v.prompt.slice(0, 50), updated_at: Date.now() / 1000 });
      }
      renderHistory();
      break;
    case "title": {
      const c = state.conversations.find((x) => x.id === ev.session_id);
      if (c) { c.title = ev.title; renderHistory(); }
      break;
    }
    case "step":
      v.body.appendChild(v.thinking);
      v.thinking.querySelector("span:last-child").textContent = ev.step > 1 ? "Reviewing results…" : "Thinking…";
      break;
    case "token":
      v.thinking.remove();
      if (!v.seg) { v.seg = v.body.appendChild(el("div", "md")); v.segText = ""; }
      v.segText += ev.content;
      v.fullText += ev.content;
      if (!v.raf) v.raf = requestAnimationFrame(() => { v.raf = 0; renderMarkdown(v.seg, v.segText, true); scrollDown(); });
      break;
    case "tool_start":
      finishSegment(v);
      v.thinking.remove();
      toolCard(v, ev);
      break;
    case "tool_end": {
      const d = v.tools[ev.id];
      if (!d) break;
      d.classList.remove("running");
      d.classList.add(ev.error ? "failed" : "done");
      d.querySelector(".spinner").remove();
      d.querySelector(".s-text").textContent = ev.error ? "failed" : "done";
      d.querySelector(".out-lbl").classList.remove("hidden");
      const out = d.querySelector(".out");
      out.classList.remove("hidden");
      out.textContent = pretty(ev.result);
      break;
    }
    case "error":
      v.failed = true;
      v.thinking.remove();
      v.body.appendChild(el("div", "error-box")).textContent = ev.message;
      break;
  }
  scrollDown();
}

function finishSegment(v) {
  if (v.seg) {
    cancelAnimationFrame(v.raf); v.raf = 0;
    renderMarkdown(v.seg, v.segText, false);
  }
  v.seg = null; v.segText = "";
}

function finalize(v) {
  finishSegment(v);
  v.thinking.remove();
  v.body.querySelectorAll(".tool.running").forEach((d) => {
    d.classList.replace("running", "failed");
    d.querySelector(".spinner")?.remove();
    d.querySelector(".s-text").textContent = "stopped";
  });
  if (v.fullText.trim()) {
    const actions = v.body.appendChild(el("div", "msg-actions"));
    const b = actions.appendChild(el("button", "", "Copy"));
    b.onclick = () => copy(v.fullText, b);
    const s = actions.appendChild(el("button", "speak", SPEAK_LABEL));
    s.title = "Read this reply aloud";
    s.onclick = () => (tts.button === s ? stopSpeaking() : speakMessage(v));
    v.speakBtn = s;
  }
}

/* ---------------- sending ---------------- */
function setBusy(b) {
  state.busy = b;
  $("#composer").classList.toggle("busy", b);
  $("#sendBtn").title = b ? "Stop" : "Send";
}

async function send(text) {
  text = text.trim();
  if (state.busy || state.pending.some((p) => p.status === "uploading")) return;
  const attachments = state.pending.filter((p) => p.status === "ready");
  if (!text && !attachments.length) return;
  stopSpeaking();
  const typed = text;
  text = text || defaultPrompt(attachments);
  state.pending = [];
  renderPending();

  $("#welcome").classList.add("hidden");
  $("#sidebar").classList.remove("open");
  addUser(text, attachments);
  const v = addBot();
  v.prompt = typed || attachments[0].name;
  setBusy(true);
  state.controller = new AbortController();

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, session_id: state.sessionId, attachments: attachments.map((a) => a.id) }),
      signal: state.controller.signal,
    });
    if (!res.ok) throw new Error(`Server returned ${res.status}`);
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i);
        buf = buf.slice(i + 2);
        for (const line of chunk.split("\n")) {
          if (line.startsWith("data: ")) handle(v, JSON.parse(line.slice(6)));
        }
      }
    }
  } catch (e) {
    if (e.name !== "AbortError") handle(v, { type: "error", message: e.message });
    else { v.aborted = true; v.body.appendChild(el("div", "hint", "Stopped.")); }
  } finally {
    finalize(v);
    setBusy(false);
    state.controller = null;
    $("#input").focus();
    loadHistory();
    const ok = !v.aborted && !v.failed && v.msg.isConnected;
    if (handsFree) {
      if (!ok) setHandsFree(false);
      else {
        // Speak the reply, then listen for the next turn (unless the user stopped it).
        const result = v.speakBtn ? await speakMessage(v) : "done";
        if (handsFree && result !== "stopped" && state.voice === "idle" && !state.busy) startRecording();
      }
    } else if (autoRead && ok && v.speakBtn) speakMessage(v);
  }
}

/* ---------------- chat history ---------------- */
function setHash(id) {
  history.replaceState(null, "", id ? `#${id}` : location.pathname);
}

async function loadHistory() {
  try {
    const res = await fetch("/api/conversations");
    if (res.ok) state.conversations = await res.json();
  } catch (e) { console.error(e); }
  renderHistory();
}

function groupLabel(ts) {
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const t = ts * 1000, day = 864e5;
  if (t >= today) return "Today";
  if (t >= today - day) return "Yesterday";
  if (t >= today - 7 * day) return "Previous 7 days";
  if (t >= today - 30 * day) return "Previous 30 days";
  return "Older";
}

const ICONS = {
  rename: `<svg viewBox="0 0 24 24" width="14" height="14"><path d="M4 20h4L19 9l-4-4L4 16v4z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/></svg>`,
  delete: `<svg viewBox="0 0 24 24" width="14" height="14"><path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  ok: `<svg viewBox="0 0 24 24" width="14" height="14"><path d="M5 12l5 5 9-10" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  cancel: `<svg viewBox="0 0 24 24" width="14" height="14"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>`,
};

function renderHistory() {
  const q = $("#historySearch").value.trim().toLowerCase();
  const items = state.conversations.filter((c) => !q || c.title.toLowerCase().includes(q));
  const nav = $("#history");
  if (!items.length) {
    nav.innerHTML = `<div class="h-empty">${q ? "No matching chats." : "Your conversations will appear here."}</div>`;
    return;
  }
  let html = "", group = null;
  for (const c of items) {
    const g = groupLabel(c.updated_at);
    if (g !== group) { html += `<div class="h-group">${g}</div>`; group = g; }
    html += `
      <div class="h-item${c.id === state.sessionId ? " active" : ""}" data-id="${c.id}">
        <button class="h-open" title="${esc(c.title)}">${esc(c.title)}</button>
        <span class="h-actions">
          <button data-act="rename" title="Rename">${ICONS.rename}</button>
          <button data-act="delete" class="danger" title="Delete">${ICONS.delete}</button>
        </span>
      </div>`;
  }
  nav.innerHTML = html;
}

function replay(messages) {
  const box = $("#messages");
  box.classList.add("instant");
  let v = null;
  const close = () => { if (v) { finalize(v); v = null; } };
  for (const m of messages) {
    if (m.role === "user") {
      close();
      addUser(m.content, m.attachments || []);
    } else if (m.role === "assistant") {
      if (!v) v = addBot();
      if (m.content) handle(v, { type: "token", content: m.content });
      for (const tc of m.tool_calls || []) {
        handle(v, { type: "tool_start", id: tc.id, name: tc.function.name, arguments: tc.function.arguments });
      }
    } else if (m.role === "tool" && v) {
      const r = m.content || "";
      handle(v, { type: "tool_end", id: m.tool_call_id, error: r.startsWith("Error"),
                  result: r.length > 4000 ? r.slice(0, 4000) + "\n...[truncated]" : r });
    }
  }
  close();
  requestAnimationFrame(() => box.classList.remove("instant"));
  scrollDown(true);
}

async function openConversation(id) {
  if (id === state.sessionId && $("#messages").children.length) { $("#sidebar").classList.remove("open"); return; }
  state.controller?.abort();
  stopSpeaking();
  const token = ++state.loadToken;
  try {
    const res = await fetch(`/api/conversations/${id}`);
    if (token !== state.loadToken) return;  // a newer click won
    if (!res.ok) { newChat(); loadHistory(); return; }
    const conv = await res.json();
    state.sessionId = conv.id;
    setHash(conv.id);
    $("#welcome").classList.add("hidden");
    $("#messages").innerHTML = "";
    replay(conv.messages);
    renderHistory();
    $("#sidebar").classList.remove("open");
    input.focus();
  } catch (e) { console.error(e); }
}

function newChat() {
  state.controller?.abort();
  stopSpeaking();
  state.loadToken++;
  state.sessionId = null;
  setHash(null);
  $("#messages").innerHTML = "";
  $("#welcome").classList.remove("hidden");
  $("#sidebar").classList.remove("open");
  renderHistory();
  input.focus();
}

function startRename(item) {
  const id = item.dataset.id;
  const conv = state.conversations.find((c) => c.id === id);
  if (!conv) return;
  const field = el("input", "h-rename");
  field.value = conv.title;
  item.replaceChildren(field);
  field.focus();
  field.select();
  let finished = false;
  const finish = async (save) => {
    if (finished) return;
    finished = true;
    const title = field.value.trim();
    if (save && title && title !== conv.title) {
      conv.title = title;
      try {
        await fetch(`/api/conversations/${id}`, {
          method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title }),
        });
      } catch (e) { console.error(e); }
    }
    renderHistory();
  };
  field.addEventListener("keydown", (e) => {
    if (e.key === "Enter") finish(true);
    if (e.key === "Escape") finish(false);
  });
  field.addEventListener("blur", () => finish(true));
}

function askDelete(item) {
  item.classList.add("confirming");
  item.querySelector(".h-open").textContent = "Delete this chat?";
  item.querySelector(".h-actions").innerHTML =
    `<button data-act="confirm-delete" class="danger" title="Delete">${ICONS.ok}</button>` +
    `<button data-act="cancel" class="ok" title="Cancel">${ICONS.cancel}</button>`;
}

async function confirmDelete(id) {
  try {
    await fetch(`/api/conversations/${id}`, { method: "DELETE" });
  } catch (e) { console.error(e); }
  state.conversations = state.conversations.filter((c) => c.id !== id);
  if (id === state.sessionId) newChat();
  else renderHistory();
}

$("#history").addEventListener("click", (e) => {
  const item = e.target.closest(".h-item");
  if (!item || item.querySelector(".h-rename")) return;
  const act = e.target.closest("button[data-act]")?.dataset.act;
  if (act === "rename") startRename(item);
  else if (act === "delete") askDelete(item);
  else if (act === "confirm-delete") confirmDelete(item.dataset.id);
  else if (act === "cancel") renderHistory();
  else if (item.classList.contains("confirming")) renderHistory();
  else openConversation(item.dataset.id);
});
$("#historySearch").addEventListener("input", renderHistory);

/* ---------------- composer ---------------- */
const input = $("#input");
const autosize = () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 200) + "px"; };
input.addEventListener("input", autosize);
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $("#composer").requestSubmit();
  }
});
$("#composer").addEventListener("submit", (e) => {
  e.preventDefault();
  if (state.busy) { state.controller?.abort(); return; }
  if (state.pending.some((p) => p.status === "uploading")) return;  // wait for uploads
  const text = input.value;
  if (!text.trim() && !state.pending.some((p) => p.status === "ready")) return;
  input.value = "";
  autosize();
  send(text);
});

/* ---------------- file uploads ---------------- */
const extOf = (name) => (name.match(/\.[^.]+$/)?.[0] || "").toLowerCase();
const IMAGE_EXTS = [".png", ".jpg", ".jpeg", ".webp", ".gif"];
const fmtSize = (b) => (b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(0)} KB` : `${(b / 1048576).toFixed(1)} MB`);

function describeFile(f) {
  const parts = [fmtSize(f.size)];
  const m = f.meta || {};
  if (m.width) parts.push(`${m.width}×${m.height}`);
  else if (m.pages) parts.push(`${m.pages} pages`);
  else if (m.slides) parts.push(`${m.slides} slides`);
  else if (m.sheets) parts.push(`${m.sheets} sheet${m.sheets > 1 ? "s" : ""}`);
  return parts.join(" · ");
}

function chipEl(f, sub, removable) {
  const ext = (f.ext || extOf(f.name)).replace(".", "");
  const c = el("div", `chip${f.status === "error" ? " error" : ""}`);
  const badge = f.preview && f.status !== "error"
    ? `<img class="thumb" src="${esc(f.preview)}" alt="" />`
    : `<span class="ext ${esc(ext)}">${esc(ext.toUpperCase().slice(0, 4))}</span>`;
  c.innerHTML = `
    ${badge}
    <span class="meta"><span class="name" title="${esc(f.name)}">${esc(f.name)}</span><span class="sub">${esc(sub)}</span></span>
    ${f.status === "uploading" ? `<span class="spinner"></span>` : ""}
    ${removable ? `<button type="button" class="x" title="Remove" data-key="${f.key}">${ICONS.cancel}</button>` : ""}`;
  return c;
}

function renderPending() {
  const box = $("#attachments");
  box.replaceChildren(...state.pending.map((p) =>
    chipEl(p, p.status === "uploading" ? "Uploading…" : p.status === "error" ? p.error : describeFile(p), true)));
  box.classList.toggle("hidden", !state.pending.length);
  $("#sendBtn").disabled = !state.busy && (state.voice !== "idle" || state.pending.some((p) => p.status === "uploading"));
}

async function uploadOne(p, file, name) {
  const form = new FormData();
  form.append("file", file, name);
  try {
    const res = await fetch("/api/files", { method: "POST", body: form });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Upload failed (${res.status})`);
    Object.assign(p, data, { status: "ready" });
    state.fileNames[data.id] = data.name;
  } catch (e) {
    Object.assign(p, { status: "error", error: e.message });
  }
  if (!state.pending.includes(p) && p.id) {  // removed while uploading
    fetch(`/api/files/${p.id}`, { method: "DELETE" }).catch(() => {});
  }
  renderPending();
}

let chipKey = 0;
function addFiles(fileList) {
  for (const file of fileList) {
    if (state.pending.length >= 10) break;
    // Pasted screenshots often arrive as "image.png"; give them a clearer name.
    const name = file.name && file.name !== "image.png" ? file.name : `pasted-image-${chipKey + 1}.png`;
    const p = { key: ++chipKey, name, size: file.size, ext: extOf(name), status: "uploading" };
    if (IMAGE_EXTS.includes(p.ext)) p.preview = URL.createObjectURL(file);
    if (!state.upload.extensions.includes(p.ext)) {
      Object.assign(p, { status: "error", error: "Unsupported file type" });
    } else if (file.size > state.upload.max_mb * 1048576) {
      Object.assign(p, { status: "error", error: `Larger than ${state.upload.max_mb} MB` });
    }
      state.pending.push(p);
    if (p.status === "uploading") uploadOne(p, file, name);
  }
  renderPending();
  input.focus();
}

$("#attachments").addEventListener("click", (e) => {
  const key = Number(e.target.closest(".x")?.dataset.key);
  if (!key) return;
  const p = state.pending.find((x) => x.key === key);
  state.pending = state.pending.filter((x) => x.key !== key);
  if (p?.id) fetch(`/api/files/${p.id}`, { method: "DELETE" }).catch(() => {});
  if (p?.preview) URL.revokeObjectURL(p.preview);
  renderPending();
});

/* ---------------- image lightbox ---------------- */
function openLightbox(src, name) {
  const box = $("#lightbox");
  box.querySelector("img").src = src;
  box.querySelector(".lb-name").textContent = name;
  box.classList.remove("hidden");
}
const closeLightbox = () => $("#lightbox").classList.add("hidden");
$("#lightbox").addEventListener("click", closeLightbox);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeLightbox(); });
$("#attachBtn").onclick = () => $("#fileInput").click();
$("#fileInput").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
input.addEventListener("paste", (e) => {
  if (e.clipboardData?.files?.length) { e.preventDefault(); addFiles(e.clipboardData.files); }
});

let dragDepth = 0;
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
window.addEventListener("dragenter", (e) => { if (hasFiles(e)) { dragDepth++; $("#dropOverlay").classList.remove("hidden"); } });
window.addEventListener("dragleave", (e) => { if (hasFiles(e) && --dragDepth <= 0) { dragDepth = 0; $("#dropOverlay").classList.add("hidden"); } });
window.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
window.addEventListener("drop", (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  dragDepth = 0;
  $("#dropOverlay").classList.add("hidden");
  addFiles(e.dataTransfer.files);
});
/* ---------------- voice input ---------------- */
const MAX_RECORDING_SECONDS = 300;
const LEVEL_BARS = 28;
const rec = { recorder: null, stream: null, chunks: [], started: 0, timer: 0, raf: 0, audioCtx: null, cancelled: false, levels: [] };
$("#recLevels").innerHTML = "<i></i>".repeat(LEVEL_BARS);

const DEFAULT_HINT = $("#hint").textContent;
let hintTimer = 0;
function showHint(message, isError = true) {
  const hint = $("#hint");
  hint.textContent = message;
  hint.classList.toggle("error", isError);
  clearTimeout(hintTimer);
  hintTimer = setTimeout(() => { hint.textContent = DEFAULT_HINT; hint.classList.remove("error"); }, 6000);
}

function setVoiceState(s) {
  state.voice = s;
  const composer = $("#composer");
  composer.classList.toggle("recording", s === "recording");
  composer.classList.toggle("transcribing", s === "transcribing");
  $("#micBtn").title = s === "recording" ? "Stop and transcribe" : s === "transcribing" ? "Transcribing…" : "Voice input (Ctrl+Shift+Space)";
  $("#micBtn").disabled = s === "transcribing";
  $("#recLabel").textContent = s === "transcribing" ? (handsFree ? "Got it, sending…" : "Transcribing…")
    : handsFree ? "Listening… just pause when you're done · Esc to exit hands-free"
    : "Listening… click ■ to finish, Esc to cancel";
  renderPending();
}

// Hands-free voice activity detection: stop after this much silence following speech,
// or give up if no speech starts at all.
const VAD = { silenceMs: 1500, noSpeechMs: 8000, minSpeechMs: 250, minLevel: 0.08 };
let handsFree = false;

function monitorLevels(analyser) {
  const data = new Uint8Array(analyser.fftSize);
  const bars = $("#recLevels").children;
  // Background-noise estimate: drops instantly in quiet moments (pauses between words), rises only
  // slowly (~7 s), so speech that starts the moment the mic opens is never mistaken for noise.
  let noise = 0.02;
  let speechSince = 0;
  rec.heard = false;
  rec.lastVoice = 0;
  // setInterval (not requestAnimationFrame) so detection keeps working if the tab is in the background.
  rec.raf = setInterval(() => {
    analyser.getByteTimeDomainData(data);
    let sum = 0;
    for (const v of data) sum += ((v - 128) / 128) ** 2;
    const level = Math.min(1, Math.sqrt(sum / data.length) * 4);
    const now = Date.now();

    noise = level < noise ? level : noise + (level - noise) * 0.01;
    if (level > Math.max(VAD.minLevel, noise * 2.5)) {
      speechSince ||= now;
      rec.lastVoice = now;
      if (now - speechSince >= VAD.minSpeechMs) rec.heard = true;
    } else {
      speechSince = 0;
    }
    if (handsFree && state.voice === "recording") {
      if (rec.heard && now - rec.lastVoice > VAD.silenceMs) stopRecording(false);
      else if (!rec.heard && now - rec.started > VAD.noSpeechMs) { rec.noSpeech = true; stopRecording(true); }
    }

    rec.levels.push(level);
    if (rec.levels.length > LEVEL_BARS) rec.levels.shift();
    for (let i = 0; i < LEVEL_BARS; i++) {
      const l = rec.levels[i - (LEVEL_BARS - rec.levels.length)] ?? 0;
      bars[i].style.height = `${3 + l * 23}px`;
    }
    const secs = Math.floor((now - rec.started) / 1000);
    $("#recTime").textContent = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
  }, 70);
}

async function startRecording() {
  stopSpeaking();
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    return showHint("Voice input isn't supported in this browser.");
  }
  try {
    rec.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  } catch (e) {
    if (handsFree) setHandsFree(false);
    return showHint(e.name === "NotAllowedError"
      ? "Microphone access is blocked. Allow it from the icon in the address bar, then try again."
      : `Microphone unavailable: ${e.message}`);
  }
  const mimeType = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"]
    .find((t) => MediaRecorder.isTypeSupported(t));
  rec.recorder = new MediaRecorder(rec.stream, mimeType ? { mimeType } : undefined);
  rec.chunks = [];
  rec.levels = [];
  rec.cancelled = false;
  rec.noSpeech = false;
  rec.recorder.ondataavailable = (e) => { if (e.data.size) rec.chunks.push(e.data); };
  rec.recorder.onstop = finishRecording;
  rec.recorder.start(250);
  rec.started = Date.now();
  $("#recTime").textContent = "0:00";

  try {
    rec.audioCtx = new AudioContext();
    rec.audioCtx.resume().catch(() => {});  // may start suspended when listening resumes on its own
    const analyser = rec.audioCtx.createAnalyser();
    analyser.fftSize = 512;
    rec.audioCtx.createMediaStreamSource(rec.stream).connect(analyser);
    monitorLevels(analyser);
  } catch { /* level meter is optional (hands-free then needs a click on ■ to finish) */ }

  rec.timer = setTimeout(() => stopRecording(false), MAX_RECORDING_SECONDS * 1000);
  setVoiceState("recording");
}

function stopRecording(cancel) {
  rec.cancelled = cancel;
  if (rec.recorder?.state === "recording") rec.recorder.stop();
}

async function finishRecording() {
  clearTimeout(rec.timer);
  clearInterval(rec.raf);
  rec.stream?.getTracks().forEach((t) => t.stop());
  rec.audioCtx?.close().catch(() => {});
  const seconds = (Date.now() - rec.started) / 1000;
  if (rec.cancelled || seconds < 0.6 || !rec.chunks.length) {
    setVoiceState("idle");
    if (rec.noSpeech && handsFree) setHandsFree(false, "Hands-free paused because I didn't hear anything. Click Hands-free to start again.");
    else if (!rec.cancelled) showHint("That was too short. Click the mic, speak, then click ■.");
    input.focus();
    return;
  }

  setVoiceState("transcribing");
  const type = rec.recorder.mimeType || "audio/webm";
  const ext = type.includes("mp4") ? "mp4" : type.includes("ogg") ? "ogg" : "webm";
  const form = new FormData();
  form.append("file", new Blob(rec.chunks, { type }), `speech.${ext}`);
  let text = "";
  try {
    const res = await fetch("/api/transcribe", { method: "POST", body: form });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Transcription failed (${res.status})`);
    text = data.text;
    if (!text) showHint("I didn't catch any speech. Try again a little closer to the mic.");
  } catch (e) {
    showHint(e.message);
  }
  setVoiceState("idle");  // show the text box again before measuring it
  if (text) {
    rec.empty = 0;
    insertTranscript(text);
    if (handsFree && !state.busy) $("#composer").requestSubmit();  // hands-free: send without pressing Enter
  } else {
    input.focus();
    // Hands-free: background noise can trigger an empty transcript; listen again a couple of times.
    if (handsFree) {
      rec.empty = (rec.empty || 0) + 1;
      if (rec.empty < 3) startRecording();
      else setHandsFree(false, "Hands-free paused: I couldn't make out any speech. Click Hands-free to try again.");
    }
  }
}

function setHandsFree(on, message) {
  handsFree = on;
  $("#handsFree").setAttribute("aria-pressed", String(on));
  $("#composer").classList.toggle("hands-free", on);
  setVoiceState(state.voice);  // refresh the listening label
  if (on) {
    rec.empty = 0;
    showHint("Hands-free is on: just talk, then pause. Ruth will answer out loud and listen again. Esc to exit.", false);
    if (!state.busy && state.voice === "idle") startRecording();
  } else {
    if (state.voice === "recording") stopRecording(true);
    stopSpeaking();
    if (message) showHint(message, false);
  }
}
$("#handsFree").onclick = () => setHandsFree(!handsFree);

function insertTranscript(text) {
  const current = input.value;
  input.value = current && !/\s$/.test(current) ? `${current} ${text}` : current + text;
  autosize();
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}

function toggleRecording() {
  if (state.voice === "recording") stopRecording(false);
  else if (state.voice === "idle") startRecording();
}

$("#micBtn").onclick = toggleRecording;
document.addEventListener("keydown", (e) => {
  if (e.code === "Space" && e.ctrlKey && e.shiftKey) { e.preventDefault(); toggleRecording(); }
  else if (e.key === "Escape" && handsFree) setHandsFree(false, "Hands-free off.");
  else if (e.key === "Escape" && state.voice === "recording") stopRecording(true);
  else if (e.key === "Escape" && tts.button) stopSpeaking();
});

/* ---------------- read aloud ---------------- */
const SPEAKER_ICON = `<svg viewBox="0 0 24 24" width="13" height="13"><path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z" fill="currentColor"/><path d="M15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>`;
const SPEAK_LABEL = `${SPEAKER_ICON} Read aloud`;
const tts = { token: 0, audio: null, finish: null, button: null, msg: null, controller: null };
const voices = { list: [], default: null, current: null };  // filled from /api/config
const preview = { voice: null, audio: null, loading: null, controller: null, cache: {} };  // cache: voice -> object URL

function setSpeakButton(btn, mode) {
  if (!btn) return;
  btn.classList.toggle("speaking", mode !== "idle");
  btn.innerHTML = mode === "loading" ? `<span class="spinner"></span> Preparing…`
    : mode === "speaking" ? `<span class="eq"><i></i><i></i><i></i></span> Stop`
    : SPEAK_LABEL;
}

function stopSpeaking() {
  stopPreview();
  tts.token++;
  tts.controller?.abort();
  tts.audio?.pause();
  tts.finish?.();
  setSpeakButton(tts.button, "idle");
  tts.msg?.classList.remove("speaking");
  Object.assign(tts, { audio: null, finish: null, button: null, msg: null, controller: null });
}

// Turn the rendered reply into plain, speakable text (no code blocks, URLs or Markdown symbols).
function speakableText(body) {
  const parts = [];
  body.querySelectorAll(":scope > .md").forEach((md) => {
    const c = md.cloneNode(true);
    c.querySelectorAll("pre").forEach((p) => p.replaceWith(" (The code is shown on screen.) "));
    c.querySelectorAll("td, th").forEach((e) => e.append(", "));
    c.querySelectorAll("p, li, h1, h2, h3, h4, h5, h6, tr, blockquote, br").forEach((e) => e.append("\n"));
    parts.push(c.textContent);
  });
  return parts.join("\n").replace(/https?:\/\/\S+/g, "").replace(/[*_#>`|]/g, "").replace(/[ \t]+/g, " ").trim();
}

// Short first chunk so speech starts quickly; later chunks are longer and fetched while the previous one plays.
function splitForSpeech(text) {
  const pieces = text.split(/(?<=[.!?]["'”’)\]]*)\s+|\n+/).map((s) => s.trim()).filter(Boolean)
    .map((s) => (/[.!?;:,]["'”’)\]]*$/.test(s) ? s : `${s}.`));
  const chunks = [];
  let cur = "";
  for (let s of pieces) {
    while (s.length > 1000) { chunks.push(s.slice(0, 1000)); s = s.slice(1000); }
    const limit = chunks.length === 0 ? 180 : 600;
    if (cur && cur.length + s.length + 1 > limit) { chunks.push(cur); cur = s; }
    else cur = cur ? `${cur} ${s}` : s;
  }
  if (cur) chunks.push(cur);
  return chunks;
}

function playUrl(url) {
  return new Promise((resolve, reject) => {
    const audio = new Audio(url);
    tts.audio = audio;
    tts.finish = resolve;
    audio.onended = () => resolve();
    audio.onerror = () => reject(new Error("Couldn't play the audio."));
    audio.play().catch((e) => reject(e.name === "NotAllowedError"
      ? new Error("The browser blocked autoplay. Click Read aloud to listen.") : e));
  });
}

async function speak(text, btn, msgEl) {
  stopSpeaking();
  const chunks = splitForSpeech(text);
  if (!chunks.length) return "done";
  const my = ++tts.token;
  const controller = new AbortController();
  Object.assign(tts, { button: btn, msg: msgEl, controller });
  setSpeakButton(btn, "loading");
  msgEl?.classList.add("speaking");

  const fetchChunk = async (t) => {
    const res = await fetch("/api/speak", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: t, voice: voices.current }), signal: controller.signal,
    });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      throw new Error(d.detail || `Read-aloud failed (${res.status})`);
    }
    return URL.createObjectURL(await res.blob());
  };

  let failed = false;
  try {
    let next = fetchChunk(chunks[0]);
    for (let i = 0; i < chunks.length; i++) {
      const url = await next;
      if (my !== tts.token) { URL.revokeObjectURL(url); return "stopped"; }
      next = i + 1 < chunks.length ? fetchChunk(chunks[i + 1]) : null;
      next?.catch(() => {});  // errors surface when awaited; this avoids an unhandled rejection if stopped early
      setSpeakButton(btn, "speaking");
      try { await playUrl(url); } finally { URL.revokeObjectURL(url); }
      if (my !== tts.token) return "stopped";
    }
  } catch (e) {
    failed = true;
    if (e.name !== "AbortError" && my === tts.token) showHint(e.message);
  }
  if (my !== tts.token) return "stopped";
  stopSpeaking();
  return failed ? "error" : "done";  // "done" | "stopped" | "error"
}

const speakMessage = (v) => speak(speakableText(v.body), v.speakBtn, v.msg);

let autoRead = false;
try { autoRead = localStorage.getItem("autoRead") === "1"; } catch {}
function setAutoRead(on) {
  autoRead = on;
  $("#autoRead").setAttribute("aria-pressed", String(on));
  $("#autoRead").title = on ? "Auto-read is on: replies are read aloud" : "Read replies aloud automatically";
  try { localStorage.setItem("autoRead", on ? "1" : "0"); } catch {}
  if (!on) stopSpeaking();
}
setAutoRead(autoRead);
$("#autoRead").onclick = () => setAutoRead(!autoRead);

/* ---------------- voice picker ---------------- */
const PLAY_ICON = `<svg viewBox="0 0 24 24" width="12" height="12"><path d="M8 5.5v13l11-6.5z" fill="currentColor"/></svg>`;
const STOP_ICON = `<svg viewBox="0 0 24 24" width="11" height="11"><rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor"/></svg>`;
const CHECK_ICON = `<svg class="check" viewBox="0 0 24 24" width="15" height="15"><path d="M5 12l5 5 9-10" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const titleCase = (s) => s.charAt(0).toUpperCase() + s.slice(1);

function initVoices(cfg) {
  voices.list = cfg.voices;
  voices.default = cfg.default;
  let saved = null;
  try { saved = localStorage.getItem("voice"); } catch {}
  voices.current = voices.list.includes(saved) ? saved : voices.default;
  $("#voiceName").textContent = titleCase(voices.current);
  renderVoiceMenu();
}

function renderVoiceMenu() {
  $("#voiceList").innerHTML = voices.list.map((v) => {
    const playing = preview.voice === v;
    const icon = playing ? (preview.loading === v ? `<span class="spinner"></span>` : STOP_ICON) : PLAY_ICON;
    return `
      <div class="vm-row${v === voices.current ? " selected" : ""}" data-voice="${v}">
        <button type="button" class="vm-pick" role="option" aria-selected="${v === voices.current}">
          ${titleCase(v)}${v === voices.default ? `<span class="tag">default</span>` : ""}${CHECK_ICON}
        </button>
        <button type="button" class="vm-play${playing ? " playing" : ""}" title="${playing ? "Stop" : `Hear ${titleCase(v)}`}">${icon}</button>
      </div>`;
  }).join("");
}

function chooseVoice(v) {
  voices.current = v;
  try { localStorage.setItem("voice", v); } catch {}
  $("#voiceName").textContent = titleCase(v);
  renderVoiceMenu();
}

function stopPreview() {
  preview.controller?.abort();
  preview.audio?.pause();
  const wasPlaying = preview.voice;
  Object.assign(preview, { voice: null, audio: null, loading: null, controller: null });
  if (wasPlaying) renderVoiceMenu();
}

async function previewVoice(v) {
  if (preview.voice === v) return stopPreview();
  stopSpeaking();  // also stops any other preview
  const controller = new AbortController();
  Object.assign(preview, { voice: v, loading: v, controller });
  renderVoiceMenu();
  try {
    if (!preview.cache[v]) {
      const res = await fetch("/api/speak", {
        method: "POST", headers: { "Content-Type": "application/json" }, signal: controller.signal,
        body: JSON.stringify({ voice: v, text: `Hi, I'm ${state.botName}. This is how I'll sound when I read my answers to you.` }),
      });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        throw new Error(d.detail || `Preview failed (${res.status})`);
      }
      preview.cache[v] = URL.createObjectURL(await res.blob());
    }
    if (preview.voice !== v) return;  // stopped or switched while loading
    preview.loading = null;
    preview.audio = new Audio(preview.cache[v]);
    preview.audio.onended = () => { if (preview.voice === v) stopPreview(); };
    renderVoiceMenu();
    await preview.audio.play();
  } catch (e) {
    if (e.name !== "AbortError" && preview.voice === v) { showHint(e.message); stopPreview(); }
  }
}

function toggleVoiceMenu(open = $("#voiceMenu").classList.contains("hidden")) {
  $("#voiceMenu").classList.toggle("hidden", !open);
  $("#voiceBtn").setAttribute("aria-expanded", String(open));
  if (open) $("#voiceList .selected .vm-pick")?.focus();
  else stopPreview();
}

$("#voiceBtn").onclick = (e) => { e.stopPropagation(); toggleVoiceMenu(); };
// Clicks inside the menu never reach the "click outside closes it" handler below. (Re-rendering the list
// detaches the clicked button, so that handler couldn't otherwise tell the click came from inside.)
$("#voiceMenu").addEventListener("click", (e) => e.stopPropagation());
$("#voiceList").addEventListener("click", (e) => {
  const row = e.target.closest(".vm-row");
  if (!row) return;
  if (e.target.closest(".vm-play")) previewVoice(row.dataset.voice);
  else { chooseVoice(row.dataset.voice); toggleVoiceMenu(false); }
});
document.addEventListener("click", (e) => {
  if (!$("#voiceMenu").classList.contains("hidden") && !e.target.closest("#voicePicker")) toggleVoiceMenu(false);
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("#voiceMenu").classList.contains("hidden")) { toggleVoiceMenu(false); $("#voiceBtn").focus(); }
});

document.querySelectorAll(".suggestion").forEach((b) => (b.onclick = () => send(b.dataset.prompt)));

$("#newChat").onclick = newChat;

loadConfig();
loadHistory();
const initialId = location.hash.slice(1);
if (ID_RE.test(initialId)) openConversation(initialId);
else input.focus();
