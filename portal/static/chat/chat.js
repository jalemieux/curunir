// chat.js — reusable chat-pane factory.
//
// createChat(config) renders a complete chat surface into a host-provided
// container and drives it over the shared wire protocol. It owns ALL chat DOM
// (the host only supplies an empty mount node) and keeps every bit of state in
// the factory closure — no globals — so a host can mount more than one instance
// (Phase 2: the portal scratchpad as a second instance sharing one connection).
//
// Portal-only concerns are reached only through injected hooks, never named
// directly: getSessionId(), hooks.onUnhandledFrame(), hooks.onTurnFinal(),
// hooks.onSocketOpen(), hooks.onFollowHandoff(). Local passes none of them.
//
// Depends on globals `marked` and `hljs` (loaded via <script> in the host).
// Canonical home: portal/static/chat/ (served by the portal and, at /static/chat, by the local console). See the design doc:
// docs/superpowers/specs/2026-06-12-local-ui-shared-chat-module-design.md

import { slashQuery as parseSlash, filterSkills } from "./skills.js";
import { initTheme } from "./theme.js";
import { buildSharedFactCard, cardKey, hasCard, parseSharedFact } from "./shared_fact.js";
import { createWork, hasThinking, workPlainText } from "./work.js";
import { chipText, levelName, renderThinkingOptions, unsupportedText } from "./thinking.js";
import {
  beginUpload,
  markUploadUndeliverable,
  applyUploadResult,
  applyDocumentCard,
  pendingIngest,
  toWireAttachments,
} from "./uploads.js";

// === Attachment limits (mirror the portal + server allowlist) ===
const MAX_IMAGE = 5 * 1024 * 1024;
const MAX_PDF = 10 * 1024 * 1024;
const MAX_DOCX = 10 * 1024 * 1024;
const MAX_XLSX = 10 * 1024 * 1024;
const MAX_TEXT = 256 * 1024;
const MAX_TOTAL = 20 * 1024 * 1024;
const IMAGE_MIMES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
const DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
const XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
const TEXT_EXTS = [".md", ".txt", ".csv", ".json", ".yaml", ".yml", ".log", ".xml", ".toml", ".ini"];

// One id per chat on the page, for the skills list.
let chatCount = 0;

// Fixed system commands shown under the skills picker's SETTINGS footer.
const SKILLS_CONFIG = [
  { icon: "🪪", label: "Identity", command: "/identity" },
  { icon: "👤", label: "Profile", command: "/profile" },
  { icon: "⚙️", label: "Preferences", command: "/preferences" },
  { icon: "❓", label: "Help", command: "/help" },
];

const TOOL_GERUNDS = {
  Read: "Reading", Write: "Writing", Edit: "Editing",
  Grep: "Searching", Glob: "Searching", Bash: "Running",
  LoadSkill: "Loading skill", WebFetch: "Fetching", Delegate: "Delegating",
};

const DOC_ICON =
  '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" ' +
  'stroke="currentColor" stroke-width="2" stroke-linecap="round" ' +
  'stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 ' +
  '2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>';
const DL_ICON =
  '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" ' +
  'stroke="currentColor" stroke-width="2" stroke-linecap="round" ' +
  'stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>' +
  '<polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" ' +
  'y2="3"/></svg>';

// === Stick-to-bottom (pure helpers, node-tested in tests/js/test_chat_scroll.mjs) ===
// The pane auto-follows a streaming response only while the reader is at (or
// within `threshold` px of) the bottom; scrolling up detaches it until they
// return. Forced scrolls (own send, history load) always win.
export function computeScrollPinned(scrollTop, scrollHeight, clientHeight, threshold = 48) {
  return scrollHeight - scrollTop - clientHeight <= threshold;
}

export function shouldAutoScroll(pinned, force) {
  return force || pinned;
}

// The well-formed entries of a final frame's `handoffs` field.
export function handoffTargets(handoffs) {
  if (!Array.isArray(handoffs)) return [];
  return handoffs.filter(
    (h) => h && typeof h.agent === "string" && h.agent
      && typeof h.session_id === "string" && h.session_id,
  );
}

// === Turn text (pure helpers, node-tested in tests/js/test_chat_turn_text.mjs) ===
// One assistant bubble holds the text of a whole turn. The agent streams the
// text of every loop iteration, including ones that end in tool calls ("I'll
// check your schedule first, then…") and ones that already talk to the user
// ("Hi, I'm Scout…"). `raw` is the stretch being streamed (in the end, the
// last one) and `interim` the earlier stretches, kept rather than overwritten
// when the last one lands. The last stretch is the answer; the earlier ones go
// under the "Worked for ..." fold (work.js), in order (#699, after #589 showed
// them all).
export function newTurnText() {
  return { interim: [], raw: "", segment: null };
}

function shelve(t) {
  if (t.raw.trim()) t.interim.push(t.raw);
  t.raw = "";
}

// Fold one live frame in. Text deltas and the final reply carry `segment`,
// which changes at a tool round. A frame without it (an older server) stays in
// the current segment, which is the old behaviour: the final reply replaces
// what was streamed.
export function applyTextFrame(t, m) {
  if (!m || !(m.delta || m.content)) return t;
  const seg = Number.isInteger(m.segment) ? m.segment : t.segment;
  if (seg !== t.segment && t.segment !== null) shelve(t);
  t.segment = seg;
  if (m.delta) t.raw += m.content || "";
  else t.raw = m.content;  // the complete text of this segment
  return t;
}

// Fold in the next assistant message of the same turn from a history
// snapshot: each earlier message's text becomes interim, the last is `raw`,
// which is what the live path arrives at.
export function applyHistoryText(t, content) {
  if (!content) return t;
  shelve(t);
  t.raw = content;
  return t;
}

// A tool step starts: the stretch written so far is now "before the step".
export function closeStretch(t) {
  shelve(t);
  return t;
}

// What the bubble shows as the answer, and the earlier stretches that go under the fold.
// The answer is the last stretch. If the turn ended on a tool step with nothing after it
// (stopped, or failed), the last stretch is still the answer: it is never folded away.
export function splitTurn(t) {
  if (t.raw.trim()) return { answer: t.raw, notes: t.interim.slice() };
  if (t.interim.length) return { answer: t.interim[t.interim.length - 1], notes: t.interim.slice(0, -1) };
  return { answer: "", notes: [] };
}

export function createChat(config) {
  const {
    container,
    connection,
    getSessionId = () => "local",
    features = {},
    hooks = {},
    voiceEntry = null,   // {href}: a Voice button by the message box that opens the voice screen; off when null.
                         // `href` may be a function: it is called for the open conversation's address.
    thinkingControl = null,   // {store, agentLabel(), onOpenSettings()}: the Thinking button; off when null
  } = config;
  const feat = {
    attachments: true, skills: true, theme: true, emptyState: true,
    // Eager document ingestion (docs/document-ingestion.md): upload on
    // attach, block send until each document's card frame lands. Off by
    // default — only hosts whose server handles `upload` frames enable it.
    eagerIngest: false,
    // Re-pull history, skills and the conversation list when the agent goes from offline
    // to online. The portal's browser can connect before the agent container has dialled
    // in, so the first requests are dropped (#334). The console's agent is in-process.
    resyncOnOnline: false,
    ...features,
  };

  // marked is shared/global; configuring it is idempotent.
  if (window.marked) {
    window.marked.setOptions({
      highlight: (code, lang) =>
        window.hljs ? window.hljs.highlightAuto(code, lang ? [lang] : undefined).value : code,
      breaks: true,
    });
  }
  // Agent text is untrusted (it can echo a web page or a mail): sanitize the HTML
  // before it reaches innerHTML, and fall back to escaped text if either library is missing.
  const md = (text) =>
    window.marked && window.DOMPurify
      ? window.DOMPurify.sanitize(window.marked.parse(text))
      : escapeHtml(text);

  // Stable per-send id so the connection layer can buffer+replay a durable
  // frame across a reconnect without the server processing it twice (the
  // server dedups on client_msg_id — mirrors the email channel's stable
  // Message-ID dedup).
  const newClientMsgId = () =>
    window.crypto && window.crypto.randomUUID
      ? window.crypto.randomUUID()
      : "cid-" + Date.now() + "-" + Math.random().toString(36).slice(2);

  // === Per-instance state ===
  let agentOnline = false;
  let staged = [];          // {filename, mime_type, data(base64), size}
  let inProgressMsg = null; // live assistant DOM node
  let historyAssistant = null;
  let skillsCache = null;
  let dragDepth = 0;

  // === DOM ===
  container.classList.add("cu-chat");
  container.innerHTML = `
    <div class="cu-toolbar">
      <div class="cu-status"><span class="cu-dot offline"></span><span class="cu-status-text">offline</span></div>
      <div class="cu-toolbar-right">
        ${feat.theme ? '<button class="cu-header-btn cu-theme" title="Toggle theme" aria-label="Toggle theme"></button>' : ""}
      </div>
    </div>
    <div class="cu-messages"></div>
    <div class="cu-footer">
      ${feat.attachments ? '<input type="file" class="cu-file-input" multiple style="display:none" accept="image/png,image/jpeg,image/gif,image/webp,application/pdf,' + DOCX_MIME + ',.docx,' + XLSX_MIME + ',.xlsx,text/plain,text/markdown,text/csv,application/json,.md,.txt,.csv,.json,.yaml,.yml,.log,.xml,.toml,.ini">' : ""}
      <div class="cu-staged"></div>
      ${feat.skills ? '<div class="cu-skillchip" hidden></div>' : ""}
      <div class="cu-composer">
        <button class="cu-collapse" type="button" title="Collapse input" aria-label="Collapse input">⌄</button>
        <textarea class="cu-input" rows="1" placeholder="Message Curunir" aria-label="Message"></textarea>
        <div class="cu-composer-row">
          ${feat.attachments ? (feat.skills
            ? '<button class="cu-attach" type="button" title="Add to the message" aria-label="Add to the message" aria-haspopup="menu" aria-expanded="false"><span class="glyph">+</span></button>'
            : '<button class="cu-attach" title="Attach files"><span class="glyph">+</span>Attach</button>') : ""}
          <span class="cu-hint">Enter to send · Shift+Enter for newline${feat.attachments ? " · drop or paste files to attach" : ""}</span>
          ${thinkingControl ? '<button type="button" class="cu-think-chip" aria-haspopup="dialog" aria-expanded="false" hidden></button>' : ""}
          ${voiceEntry ? '<a class="cu-voice" href="#" aria-label="Start a voice conversation" title="Voice"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M4 10v4M8 6v12M12 3v18M16 7v10M20 10v4"/></svg></a>' : ""}
          <button class="cu-send" data-mode="send" title="Send" aria-label="Send">↑</button>
        </div>
        ${feat.attachments ? '<div class="cu-drop-hint">Drop files to attach</div>' : ""}
        ${thinkingControl ? '<div class="cu-think-panel" role="dialog" aria-label="Thinking" hidden></div>' : ""}
        ${feat.skills ? '<div class="cu-slash" id="cu-slash-' + (++chatCount) + '" role="listbox" aria-label="Skills" hidden></div>' : ""}
        ${feat.skills && feat.attachments ? '<div class="cu-addmenu" role="menu" hidden><button type="button" role="menuitem" data-act="attach">Attach a file</button><button type="button" role="menuitem" data-act="skill">Use a skill\u2026</button></div>' : ""}
      </div>
    </div>
    <div class="cu-offline-overlay" hidden>
      <div class="cu-offline-card" role="alertdialog" aria-live="polite" aria-label="Agent offline">
        <div class="cu-offline-spinner"></div>
        <div class="cu-offline-title">Connecting to your agent…</div>
        <div class="cu-offline-sub">This screen will clear automatically once it connects.</div>
      </div>
    </div>`;

  const $ = (sel) => container.querySelector(sel);
  const messagesEl = $(".cu-messages");
  const footerEl = $(".cu-footer");
  if (thinkingControl) $(".cu-composer").classList.add("has-think");
  if (voiceEntry) $(".cu-composer").classList.add("has-voice");
  const voiceLink = voiceEntry ? $(".cu-voice") : null;
  // The voice screen continues the open conversation, so its address names it.
  function refreshVoiceLink() {
    if (!voiceLink) return;
    voiceLink.setAttribute("href", typeof voiceEntry.href === "function" ? voiceEntry.href(getSessionId()) : voiceEntry.href);
  }
  if (voiceLink) {
    refreshVoiceLink();
    for (const ev of ["pointerdown", "focus", "keydown"]) voiceLink.addEventListener(ev, refreshVoiceLink);
  }
  const inputEl = $(".cu-input");
  const sendBtn = $(".cu-send");
  const composerEl = $(".cu-composer");
  const collapseHandle = $(".cu-collapse");
  const statusDot = $(".cu-status .cu-dot");
  const statusText = $(".cu-status-text");
  const stagedEl = $(".cu-staged");
  const fileInput = feat.attachments ? $(".cu-file-input") : null;
  const attachBtn = feat.attachments ? $(".cu-attach") : null;
  const dropHint = feat.attachments ? $(".cu-drop-hint") : null;
  const skillChip = feat.skills ? $(".cu-skillchip") : null;
  const slashEl = feat.skills ? $(".cu-slash") : null;
  const addMenu = feat.skills && feat.attachments ? $(".cu-addmenu") : null;
  const themeBtn = feat.theme ? $(".cu-theme") : null;
  const offlineOverlay = $(".cu-offline-overlay");
  const offlineTitle = $(".cu-offline-title");
  const offlineSub = $(".cu-offline-sub");

  // Global singletons (one per page is fine; created on first instance).
  ensurePrintDoc();

  // === Theme ===
  if (feat.theme) initTheme(themeBtn);

  // === Thinking button ===
  // The setting lives in the store (thinking.js); the Settings page reads the same one.
  const THINK_ICON = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z"/></svg>';
  const thinkChip = thinkingControl ? $(".cu-think-chip") : null;
  const thinkPanel = thinkingControl ? $(".cu-think-panel") : null;
  function renderThinkChip() {
    if (!thinkChip) return;
    const st = thinkingControl.store.state;
    thinkChip.hidden = !st;
    if (!st) return;
    const off = st.supported === false;
    // Icon alone at the default; the level's word appears only once one is chosen.
    const set = !off && !!st.level;
    thinkChip.innerHTML = THINK_ICON + (set ? '<span class="lvl"></span>' : "");
    if (set) thinkChip.querySelector(".lvl").textContent = levelName(st.level);
    thinkChip.classList.toggle("set", set);
    thinkChip.title = chipText(st);
    thinkChip.setAttribute("aria-label", chipText(st));
    thinkChip.setAttribute("aria-disabled", off ? "true" : "false");
    thinkChip.classList.toggle("dis", off);
  }
  function renderThinkPanel() {
    if (!thinkPanel || thinkPanel.hidden) return;
    const st = thinkingControl.store.state;
    const hadFocus = thinkPanel.contains(document.activeElement);  // re-drawing must not drop it
    thinkPanel.innerHTML = "";
    const h = document.createElement("div");
    h.className = "cu-think-head";
    const who = [thinkingControl.agentLabel && thinkingControl.agentLabel(), st && st.model].filter(Boolean).join(" \u00b7 ");
    h.textContent = "Thinking" + (who ? " \u00b7 " + who : "");
    thinkPanel.appendChild(h);
    if (st && st.supported === false) {
      const n = document.createElement("div");
      n.className = "cu-think-note"; n.setAttribute("role", "status");
      n.textContent = unsupportedText(st);
      thinkPanel.appendChild(n);
      return;
    }
    if (hadFocus) queueMicrotask(keepThinkFocus);
    const opts = document.createElement("div");
    opts.className = "cu-think-opts";
    renderThinkingOptions(opts, st, { name: "cu-think", onChoose: (v) => thinkingControl.store.set(v) });
    thinkPanel.appendChild(opts);
    const f = document.createElement("div");
    f.className = "cu-think-foot";
    const err = thinkingControl.store.error;
    f.textContent = err || (thinkingControl.store.saved ? "Saved. Applies from your next message." : "Applies from your next message.");
    if (err) f.setAttribute("role", "alert");
    thinkPanel.appendChild(f);
    if (thinkingControl.onOpenSettings) {
      const a = document.createElement("button");
      a.type = "button"; a.className = "cu-think-link"; a.textContent = "Change this in Settings";
      a.addEventListener("click", () => { closeThinkPanel(false); thinkingControl.onOpenSettings(); });
      thinkPanel.appendChild(a);
    }
  }
  function keepThinkFocus() {
    const c = thinkPanel.querySelector("input:checked") || thinkPanel.querySelector("input,button");
    if (c) c.focus();
  }
  function openThinkPanel() {
    thinkPanel.hidden = false;
    thinkChip.setAttribute("aria-expanded", "true");
    renderThinkPanel();
    const first = thinkPanel.querySelector("input:checked") || thinkPanel.querySelector("input,button");
    if (first) first.focus();
  }
  function closeThinkPanel(refocus = true) {
    if (!thinkPanel || thinkPanel.hidden) return;
    thinkPanel.hidden = true;
    thinkChip.setAttribute("aria-expanded", "false");
    if (refocus) thinkChip.focus();
  }
  if (thinkingControl) {
    thinkingControl.store.subscribe(() => { renderThinkChip(); renderThinkPanel(); });
    thinkChip.addEventListener("click", () => (thinkPanel.hidden ? openThinkPanel() : closeThinkPanel()));
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !thinkPanel.hidden) { e.stopPropagation(); closeThinkPanel(); } });
    document.addEventListener("click", (e) => {
      if (!thinkPanel.hidden && !thinkPanel.contains(e.target) && !thinkChip.contains(e.target)) closeThinkPanel(false);
    });
    renderThinkChip();
  }

  // === Status / offline ===
  // True once the server has said the agent is not online since the last bootstrap: the
  // requests that bootstrap sent may have gone nowhere, so the next online edge repeats them.
  // (A page that loads with the agent already online sees no such frame: one bootstrap.)
  let offlineSinceBootstrap = false;
  function setStatus(state) {
    statusDot.className = "cu-dot " + state;
    statusText.textContent = state;
    const wasOnline = agentOnline;
    agentOnline = state === "online";
    if (agentOnline && !wasOnline && feat.resyncOnOnline && offlineSinceBootstrap) bootstrap();
    offlineOverlay.hidden = state === "online";
    // While the card shows, the messages and the composer behind it are out of
    // the tab order and the accessibility tree; the toolbar stays usable.
    messagesEl.inert = state !== "online";
    footerEl.inert = state !== "online";
    if (state === "reconnecting") {
      offlineTitle.textContent = "Connecting to your agent…";
      offlineSub.textContent = "This screen will clear automatically once it connects.";
    } else if (state === "offline") {
      offlineTitle.textContent = "Agent offline";
      offlineSub.textContent = "Your agent isn't connected right now. This screen will clear automatically once it reconnects.";
    }
    if (!agentOnline && inProgressMsg) {
      finishTurn(inProgressMsg);
      inProgressMsg.classList.remove("stopping");
      inProgressMsg = null;
    }
    updateComposerMode();
  }

  // Send / Stop and the grey empty state. Call it whenever a reply opens or closes, the text
  // field changes or is cleared, or a file is staged or removed (input handler, renderStaged, send).
  function updateComposerMode() {
    const responding = inProgressMsg !== null;
    if (responding && agentOnline) {
      sendBtn.dataset.mode = "stop";
      sendBtn.textContent = "■"; sendBtn.title = "Stop";
      sendBtn.setAttribute("aria-label", "Stop"); sendBtn.disabled = false;
    } else {
      sendBtn.dataset.mode = "send";
      sendBtn.textContent = "↑"; sendBtn.title = "Send";
      sendBtn.setAttribute("aria-label", "Send"); sendBtn.disabled = !agentOnline;
    }
    // Nothing to send: a quiet grey circle, never a hidden or missing button.
    const nothing = sendBtn.dataset.mode === "send" && !inputEl.value.trim() && staged.length === 0 && !skillPick;
    sendBtn.classList.toggle("empty", nothing);
    if (nothing) sendBtn.setAttribute("aria-disabled", "true"); else sendBtn.removeAttribute("aria-disabled");
  }

  // === Bootstrap ===
  function bootstrap() {
    if (voiceLink) refreshVoiceLink();
    offlineSinceBootstrap = false;
    if (thinkingControl) thinkingControl.store.refresh();
    connection.send({ content: "", command: "history_request", session_id: getSessionId() });
    if (feat.skills) connection.send({ command: "skills_request", session_id: getSessionId() });
    if (feat.eagerIngest) {
      // A reconnect may have eaten upload_result/document_card frames;
      // re-upload anything still in flight so entries can't stay blocked.
      for (const e of staged) {
        if (e.status && e.status !== "ready") uploadEntry(e);
      }
      renderStaged();
    }
    if (hooks.onSocketOpen) hooks.onSocketOpen();
  }

  // === Inbound frame routing ===
  function handleFrame(msg) {
    if (msg.type === "agent_status") {
      if (msg.status !== "online") offlineSinceBootstrap = true;
      setStatus(msg.status);
      return;
    }
    if (msg.type === "upload_result") {
      if (applyUploadResult(staged, msg)) renderStaged();
      return;
    }
    if (msg.type === "document_card") {
      if (applyDocumentCard(staged, msg)) renderStaged();
      return;
    }
    if (msg.session_id && msg.session_id !== getSessionId()) {
      if (hooks.onUnhandledFrame) hooks.onUnhandledFrame(msg);
      return;
    }
    if (msg.type === "confirm_shared_fact") { renderSharedFact(msg); return; }
    if (msg.type === "reasoning_delta") { renderReasoning(msg); return; }
    if (msg.type === "history_snapshot") { renderHistorySnapshot(msg.messages || []); return; }
    if (msg.type === "skills_snapshot") { handleSkillsSnapshot(msg.skills || []); return; }
    if (msg.type) { if (hooks.onUnhandledFrame) hooks.onUnhandledFrame(msg); return; }
    renderAgentChunk(msg);
  }

  // A fact an assistant proposes to share with every assistant (#752): a card in the stream.
  // One card for each proposal while it is in the list; a repeated frame is not drawn twice, and
  // a frame after the list was cleared (a reload of the history, a session switch) draws again.
  function renderSharedFact(msg) {
    const fact = parseSharedFact(msg);
    if (!fact || hasCard(messagesEl, cardKey(fact))) return;
    const wrap = document.createElement("div");
    wrap.className = "msg cu-fact-msg";
    wrap.dataset.key = cardKey(fact);
    wrap.appendChild(buildSharedFactCard(fact, fact.sessionId || getSessionId(), (f) => connection.send(f)));
    messagesEl.appendChild(wrap);
    scrollToBottom();
  }

  function renderHistorySnapshot(messages) {
    messagesEl.innerHTML = "";
    inProgressMsg = null;
    historyAssistant = null;
    for (const m of messages) renderHistoryEntry(m);
    if (!messages.length && feat.emptyState) renderEmptyState();
    for (const el of messagesEl.querySelectorAll(".msg.assistant")) { finishTurn(el); appendResponseActions(el); }
    updateComposerMode();
  }

  function handleSkillsSnapshot(skills) {
    skillsCache = skills;
    if (slashEl && !slashEl.hidden) renderSlash();
    if (feat.emptyState && messagesEl.querySelector(".empty-state")) renderEmptyState();
  }

  // === Message rendering ===
  function setUserBody(bodyEl, content) {
    const text = content || "";
    const leading = text.length - text.trimStart().length;
    const match = text.slice(leading).match(/^\/[A-Za-z][\w-]*/);
    if (match) {
      bodyEl.textContent = "";
      const code = document.createElement("code");
      code.className = "slash-cmd";
      code.textContent = match[0];
      bodyEl.appendChild(code);
      const remainder = text.slice(leading + match[0].length);
      if (remainder) bodyEl.appendChild(document.createTextNode(remainder));
    } else {
      bodyEl.textContent = text;
    }
  }

  function renderHistoryEntry(m) {
    if (m.role === "user") {
      historyAssistant = null;
      const el = appendMessage("user");
      setUserBody(el.querySelector(".body"), m.content || "");
      renderAttachments(el, m.attachments);
    } else if (m.role === "assistant") {
      const el = historyAssistant || (historyAssistant = appendMessage("assistant"));
      if (m.content) {
        applyHistoryText(turnText(el), m.content);
        renderTurnText(el);
      }
      startSteps(el, m.tool_calls);
      renderAttachments(el, m.attachments);
    } else if (m.role === "system") {
      historyAssistant = null;
      const el = appendMessage("assistant");
      el.querySelector(".body").innerHTML = `<em class="system-msg">${escapeHtml(m.content)}</em>`;
    }
  }

  // Per-bubble turn text (see newTurnText); the DOM is rendered from it.
  function turnText(msgEl) {
    return msgEl._turnText || (msgEl._turnText = newTurnText());
  }

  // Paint a bubble from its turn text: the answer (the last stretch) in .body. Earlier
  // stretches are under the fold. body.dataset.raw is the answer, so Copy and Print give it.
  function renderTurnText(msgEl) {
    // While the turn runs, only the stretch being written is the answer: the rest has folded.
    // (If the turn ends on a step, finishTurn takes the last stretch back out of the fold.)
    const answer = turnText(msgEl).raw;
    const body = msgEl.querySelector(".body");
    if (body.dataset.raw !== answer) {
      body.dataset.raw = answer;
      body.innerHTML = answer ? md(answer) : "";
    }
  }

  // === The fold: what the agent did before it answered (work.js) ===
  const works = new WeakMap();   // assistant message element -> the fold's controller
  function workFor(msgEl) {
    let w = works.get(msgEl);
    if (!w) {
      w = createWork(msgEl, { renderMd: md, toStatusLabel, startedAt: msgEl._startedAt ?? null });
      works.set(msgEl, w);
    }
    return w;
  }

  // Text the turn has finished with moves under the fold, in order.
  function syncFoldedText(msgEl) {
    const t = turnText(msgEl);
    const done = msgEl._foldedTexts || 0;
    for (let i = done; i < t.interim.length; i++) workFor(msgEl).text(t.interim[i]);
    msgEl._foldedTexts = t.interim.length;
  }

  // A tool step starts: what was written so far is "before the step" and folds now.
  function startSteps(msgEl, calls) {
    if (!calls || !calls.length) return;
    closeStretch(turnText(msgEl));
    syncFoldedText(msgEl);
    const w = workFor(msgEl);
    for (const line of calls) w.step(line);
    renderTurnText(msgEl);
  }

  const STOPPED_MARK = "(interrupted)";
  // A turn that did not finish says so, and the last stretch the agent wrote stays open.
  function noteOutcome(msgEl, outcome, said) {
    const n = document.createElement("div");
    n.className = "stopped-note" + (outcome === "failed" ? " err" : "");
    n.setAttribute("role", outcome === "failed" ? "alert" : "status");
    const where = msgEl.querySelector(".body").dataset.raw ? " The text above is where it got to." : "";
    n.textContent = outcome === "failed"
      ? "The reply failed" + (said ? ": " + said : ".") + where
      : "Stopped." + where;
    msgEl.querySelector(".body").after(n);
  }

  // The turn is over, or was cut off. If it ended on a step with nothing after it, the last
  // stretch is the answer and comes back out of the fold.
  function finishTurn(msgEl) {
    if (!msgEl) return;
    const t = turnText(msgEl);
    if (!t.raw.trim() && t.interim.length) {
      const w = works.get(msgEl);
      if (w) {
        const back = w.takeLastText();
        if (back) { t.interim.pop(); t.raw = back; msgEl._foldedTexts = t.interim.length; }
      }
    }
    const w = works.get(msgEl);
    if (w) w.finish();
    renderTurnText(msgEl);
  }

  function toStatusLabel(summary) {
    const sp = summary.indexOf(" ");
    const verb = sp === -1 ? summary : summary.slice(0, sp);
    const g = TOOL_GERUNDS[verb];
    return (g ? g + summary.slice(sp) : summary) + "…";
  }

  function appendResponseActions(msgEl) {
    if (!msgEl || !msgEl.classList.contains("assistant")) return;
    const body = msgEl.querySelector(".body");
    if (!body || !body.dataset.raw) return;
    const existing = msgEl.querySelector(".response-actions");
    if (existing) existing.remove();
    const wrap = document.createElement("div");
    wrap.className = "response-actions";
    const copyBtn = document.createElement("button");
    copyBtn.type = "button"; copyBtn.className = "resp-action"; copyBtn.textContent = "Copy";
    copyBtn.setAttribute("aria-label", "Copy response");
    // Copy and Print follow what is on screen: the answer, plus the fold if it is open.
    copyBtn.addEventListener("click", () => copyResponse(shownText(msgEl, body), copyBtn));
    const printBtn = document.createElement("button");
    printBtn.type = "button"; printBtn.className = "resp-action"; printBtn.textContent = "Print";
    printBtn.setAttribute("aria-label", "Print response");
    printBtn.addEventListener("click", () => printResponse(msgEl, body));
    wrap.appendChild(copyBtn); wrap.appendChild(printBtn);
    msgEl.appendChild(wrap);
  }

  // A reply whose turn handed the request to a sibling agent carries
  // `handoffs: [{agent, session_id}]`. Offer one button per handoff; the page
  // (hooks.onFollowHandoff) switches agent and opens that conversation.
  function appendHandoffActions(msgEl, handoffs) {
    if (!msgEl || !hooks.onFollowHandoff) return;
    const list = handoffTargets(handoffs);
    if (!list.length) return;
    const wrap = document.createElement("div");
    wrap.className = "response-actions handoff-actions";
    for (const h of list) {
      const btn = document.createElement("button");
      btn.type = "button"; btn.className = "resp-action handoff-follow";
      btn.textContent = `Continue with ${h.agent} →`;
      btn.addEventListener("click", () => hooks.onFollowHandoff(h));
      wrap.appendChild(btn);
    }
    msgEl.appendChild(wrap);
  }

  function shownText(msgEl, body) {
    const w = works.get(msgEl);
    return w && w.isOpen() ? workPlainText(w.log) + "\n\n" + body.dataset.raw : body.dataset.raw;
  }

  async function copyResponse(rawText, btn) {
    const original = btn.textContent;
    let ok = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(rawText); ok = true;
      } else {
        const ta = document.createElement("textarea");
        ta.value = rawText; ta.setAttribute("readonly", "");
        ta.style.position = "fixed"; ta.style.top = "-1000px"; ta.style.opacity = "0";
        document.body.appendChild(ta); ta.select();
        try { ok = document.execCommand("copy"); } catch {}
        document.body.removeChild(ta);
      }
    } catch {}
    btn.textContent = ok ? "Copied" : "Copy failed";
    setTimeout(() => { btn.textContent = original; }, 1500);
  }

  function printResponse(msgEl, bodyEl) {
    const printDoc = document.getElementById("cu-print-doc");
    if (!printDoc || !bodyEl) return;
    const w = works.get(msgEl);
    printDoc.innerHTML = (w && w.isOpen() ? w.el.querySelector(".work-body").innerHTML : "") + bodyEl.innerHTML;
    const prevTitle = document.title;
    document.title = "Curunir response";
    window.addEventListener("afterprint", () => {
      document.title = prevTitle; printDoc.innerHTML = "";
    }, { once: true });
    window.print();
  }

  // The model's reasoning, live only (the server never saves it). It goes into the fold,
  // as text (it is model output, never HTML).
  function renderReasoning(m) {
    if (typeof m.content !== "string" || !m.content) return;
    // A frame with no reply in progress is a stray (it arrived after the turn ended): ignore
    // it rather than open an empty bubble. send() creates the in-progress bubble, so
    // reasoning during a turn the user started is kept.
    if (!inProgressMsg) return;
    workFor(inProgressMsg).thinking(m.content);
    scrollToBottom();
  }

  // Thinking is on, the model supports it, and the turn ended with an answer but no
  // reasoning arrived: say so, so a missing line does not look like a broken one.
  function noteNoThinking(msgEl) {
    const st = thinkingControl && thinkingControl.store.state;
    if (!st || st.supported === false || !st.level || !msgEl) return;
    const w = works.get(msgEl);
    if (w && hasThinking(w.log)) return;
    const body = msgEl.querySelector(".body");
    if (!body || !body.dataset.raw || msgEl.querySelector(".nothink")) return;
    const n = document.createElement("div");
    n.className = "nothink";
    n.textContent = "This model did not share its thinking.";
    msgEl.insertBefore(n, body);
  }

  function renderAgentChunk(m) {
    if (!inProgressMsg) inProgressMsg = appendMessage("assistant", true);
    // The answer has started: the model has stopped thinking.
    if ((m.delta && m.content) || m.final) { const w = works.get(inProgressMsg); if (w) w.settleThinking(); }
    applyTextFrame(turnText(inProgressMsg), m);
    renderTurnText(inProgressMsg);
    startSteps(inProgressMsg, m.tool_calls);
    renderAttachments(inProgressMsg, m.attachments);
    if (m.final) {
      // A stop is not an answer: the server ends an interrupted turn with this marker. Drop it,
      // keep the last stretch the agent wrote as the answer, and say the turn was stopped.
      // The server marks a turn that did not finish: `outcome` is "failed" or "stopped" on the
      // final frame, absent for a normal reply. An older server sends no `outcome` for a stop,
      // only the marker text, so that exact text is still matched as a fallback.
      const outcome = m.outcome === "failed" || m.outcome === "stopped" ? m.outcome
        : m.content === STOPPED_MARK ? "stopped" : null;
      const said = outcome === "failed" ? m.content : "";
      if (outcome) { turnText(inProgressMsg).raw = ""; }
      finishTurn(inProgressMsg);
      if (outcome) noteOutcome(inProgressMsg, outcome, said); else noteNoThinking(inProgressMsg);
      inProgressMsg.classList.remove("stopping");
      appendResponseActions(inProgressMsg);
      appendHandoffActions(inProgressMsg, m.handoffs);
      inProgressMsg = null;
      if (hooks.onTurnFinal) hooks.onTurnFinal();
    }
    updateComposerMode();
    scrollToBottom();
  }

  function renderAttachments(parent, atts) {
    if (!atts || !atts.length) return;
    const wrap = document.createElement("div");
    wrap.className = "attachments";
    for (const a of atts) {
      const name = a.filename || a.path || "file";
      const hasData = typeof a.data === "string";
      if (hasData && typeof a.mime_type === "string" && a.mime_type.startsWith("image/")) {
        const img = document.createElement("img");
        img.className = "attachment-image";
        img.src = "data:" + a.mime_type + ";base64," + a.data;
        img.alt = name; img.title = name + " · click to download";
        img.onclick = () => downloadAttachment(a);
        wrap.appendChild(img);
        continue;
      }
      const ext = name.includes(".") ? name.split(".").pop().toUpperCase() : "";
      const downloadable = hasData;
      const card = document.createElement("span");
      card.className = "attachment-card";
      card.innerHTML =
        '<span class="badge">' + DOC_ICON + '</span><span class="meta"><span class="fname"></span>' +
        '<span class="fsub"></span></span>' + (downloadable ? '<span class="dl">' + DL_ICON + '</span>' : '');
      card.querySelector(".fname").textContent = name;
      card.querySelector(".fsub").textContent = downloadable
        ? (ext ? ext + " · click to download" : "Click to download")
        : (ext ? ext + " file" : "Attachment");
      if (downloadable) {
        card.classList.add("downloadable");
        card.title = "Download";
        card.onclick = () => downloadAttachment(a);
      }
      wrap.appendChild(card);
    }
    if (parent.classList && parent.classList.contains("user")) {
      const body = parent.querySelector(".body");
      body.insertBefore(wrap, body.firstChild);
    } else {
      parent.appendChild(wrap);
    }
  }

  function downloadAttachment(a) {
    const bin = atob(a.data);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const blob = new Blob([bytes], { type: a.mime_type || "application/octet-stream" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url; link.download = a.filename || "download";
    document.body.appendChild(link); link.click(); link.remove();
    URL.revokeObjectURL(url);
  }

  function appendMessage(role, thinking = false) {
    const es = messagesEl.querySelector(".empty-state");
    if (es) es.remove();
    const el = document.createElement("div");
    el.className = `msg ${role}`;
    el.innerHTML = `<div class="role">${role === "user" ? "you" : "curunir"}</div><div class="body"></div>`;
    messagesEl.appendChild(el);
    // A reply in progress shows the "Working" line at once; its start time is the turn's.
    if (thinking) { el._startedAt = Date.now(); workFor(el); }
    // New bubbles (own send, history load) always scroll; only streaming
    // deltas into an existing bubble respect the reader's position.
    scrollToBottom(true);
    return el;
  }

  // Updated on user scrolls; content growth fires no scroll event, so a
  // pinned reader stays pinned while the stream grows the pane. The
  // programmatic scroll below lands at the bottom and re-confirms the flag.
  let scrollPinned = true;
  messagesEl.addEventListener("scroll", () => {
    scrollPinned = computeScrollPinned(
      messagesEl.scrollTop, messagesEl.scrollHeight, messagesEl.clientHeight);
  });

  function scrollToBottom(force = false) {
    if (!shouldAutoScroll(scrollPinned, force)) return;
    scrollPinned = true;
    requestAnimationFrame(() => { messagesEl.scrollTop = messagesEl.scrollHeight; });
  }

  // === Empty state ===
  function renderEmptyState() {
    const existing = messagesEl.querySelector(".empty-state");
    if (existing) existing.remove();
    const wrap = document.createElement("div");
    wrap.className = "empty-state";
    const greeting = document.createElement("div");
    greeting.className = "es-greeting";
    greeting.textContent = "What would you like to do?";
    wrap.appendChild(greeting);
    const skills = (skillsCache || []).filter((s) => s.starter);
    if (skills.length) {
      const list = document.createElement("div");
      list.className = "es-list";
      for (const s of skills) {
        const row = document.createElement("div");
        row.className = "es-starter";
        row.innerHTML = '<span class="es-arrow">→</span><span class="es-text"></span>';
        row.querySelector(".es-text").textContent = s.summary;
        row.addEventListener("click", () => fillComposer("/" + s.name + " "));
        list.appendChild(row);
      }
      wrap.appendChild(list);
    }
    messagesEl.appendChild(wrap);
  }

  function fillComposer(text) {
    inputEl.value = text;
    inputEl.focus();
    inputEl.setSelectionRange(text.length, text.length);
    inputEl.dispatchEvent(new Event("input"));
  }

  // === Skills: the plus menu, the "/" list and the chip ===
  // A skill is chosen from one list. Choosing puts it in a chip above the box; Send then sends
  // "/<skill> <text>", the same message as typing it. Typing "/" at the start of an empty box opens
  // the list too; the commands under SETTINGS run at once, as before.
  let skillPick = null;           // {name, display_name} chosen, not yet sent
  let slashItems = [], slashIdx = 0;
  const skillText = (text) => (skillPick ? "/" + skillPick.name + (text ? " " + text : "") : text);

  function renderSkillChip() {
    if (!skillChip) return;
    skillChip.hidden = !skillPick;
    skillChip.innerHTML = "";
    if (skillPick) {
      const label = document.createElement("span");
      label.textContent = "Skill: " + skillPick.display_name;
      const x = document.createElement("button");
      x.type = "button"; x.setAttribute("aria-label", "Remove the skill " + skillPick.display_name); x.textContent = "\u00d7";
      x.addEventListener("click", () => { skillPick = null; renderSkillChip(); setPlaceholder(); updateComposerMode(); inputEl.focus(); });
      skillChip.append(label, x);
    }
    setPlaceholder();
  }

  // "/" followed by no space: the text typed so far filters the list.
  const slashQuery = () => parseSlash(inputEl.value);
  function renderSlash() {
    const q = slashQuery() ?? "";
    slashItems = [];
    slashEl.innerHTML = "";
    if (skillsCache === null) {
      slashEl.innerHTML = '<div class="cu-skills-empty">Loading\u2026</div>';
      return;
    }
    slashItems = filterSkills(skillsCache, SKILLS_CONFIG, q);
    if (!slashItems.length) {
      slashEl.innerHTML = '<div class="cu-skills-empty">' + (skillsCache.length ? "No matches." : "No skills available yet.") + "</div>";
      return;
    }
    slashIdx = Math.min(slashIdx, slashItems.length - 1);
    let cmdLabel = false;
    slashItems.forEach((it, i) => {
      if (it.cmd && !cmdLabel) {
        cmdLabel = true;
        const l = document.createElement("div"); l.className = "cu-skills-config-label"; l.textContent = "SETTINGS"; slashEl.appendChild(l);
      }
      const row = document.createElement("div");
      row.className = "skill-row" + (it.cmd ? " config" : "") + (i === slashIdx ? " sel" : "");
      row.id = slashEl.id + "-" + i; row.setAttribute("role", "option"); row.setAttribute("aria-selected", i === slashIdx ? "true" : "false");
      if (it.cmd) {
        row.innerHTML = '<span class="skill-icon"></span><div class="skill-name"></div>';
        row.querySelector(".skill-icon").textContent = it.cmd.icon;
        row.querySelector(".skill-name").textContent = it.cmd.label;
      } else {
        row.innerHTML = '<div><div class="skill-name"></div><div class="skill-summary"></div></div>';
        row.querySelector(".skill-name").textContent = it.skill.display_name;
        row.querySelector(".skill-summary").textContent = it.skill.summary;
      }
      // pointerdown, not click: the box must keep the focus while a row is chosen.
      row.addEventListener("pointerdown", (e) => { e.preventDefault(); pickSlash(it); });
      slashEl.appendChild(row);
    });
    inputEl.setAttribute("aria-activedescendant", slashEl.id + "-" + slashIdx);
    slashEl.querySelector(".sel")?.scrollIntoView({ block: "nearest" });
  }
  function updateSlash() {
    if (!slashEl) return;
    const open = slashQuery() !== null;
    if (open && slashEl.hidden) {
      slashIdx = 0;
      if (skillsCache === null) connection.send({ command: "skills_request", session_id: getSessionId() });
    }
    slashEl.hidden = !open;
    inputEl.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) { inputEl.setAttribute("aria-controls", slashEl.id); renderSlash(); } else inputEl.removeAttribute("aria-activedescendant");
  }
  function closeSlash() { if (slashEl) { slashEl.hidden = true; inputEl.setAttribute("aria-expanded", "false"); inputEl.removeAttribute("aria-activedescendant"); } }
  function pickSlash(it) {
    inputEl.value = "";
    closeSlash();
    autosizeInput();
    if (it.cmd) { launchSkill(it.cmd.command); return; }
    skillPick = { name: it.skill.name, display_name: it.skill.display_name };
    renderSkillChip();
    updateComposerMode();
    inputEl.focus();
  }
  // Keys while the list is open; true when it took the key.
  function slashKey(e) {
    if (!slashEl || slashEl.hidden) return false;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (slashItems.length) { slashIdx = (slashIdx + (e.key === "ArrowDown" ? 1 : slashItems.length - 1)) % slashItems.length; renderSlash(); }
      return true;
    }
    if ((e.key === "Enter" && !e.shiftKey) || e.key === "Tab") {
      if (!slashItems.length) return false;
      e.preventDefault(); pickSlash(slashItems[slashIdx]); return true;
    }
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeSlash(); return true; }
    return false;
  }

  // The plus: attach a file, or use a skill (which types the "/" for you).
  function closeAddMenu(refocus) {
    if (!addMenu || addMenu.hidden) return;
    addMenu.hidden = true; attachBtn.setAttribute("aria-expanded", "false");
    if (refocus) attachBtn.focus();
  }
  function openAddMenu() {
    addMenu.hidden = false; attachBtn.setAttribute("aria-expanded", "true");
    addMenu.querySelector("button").focus();
  }

  function launchSkill(slashText) {
    if (!agentOnline) return;
    const delivered = connection.send({
      command: "slash", text: slashText, session_id: getSessionId(),
      client_msg_id: newClientMsgId(), durable: true,
    });
    if (!delivered) return;
    const el = appendMessage("user");
    setUserBody(el.querySelector(".body"), slashText);
    if (!inProgressMsg) inProgressMsg = appendMessage("assistant", true);
    updateComposerMode();
  }

  // === Send / interrupt ===
  function send() {
    const content = skillText(inputEl.value.trim());
    if (!content && staged.length === 0) return;
    if (!agentOnline) return;
    if (content.startsWith("/") && staged.length === 0) {
      // Durable: buffered + replayed if the socket is mid-reconnect. Only
      // paint the optimistic bubble once delivery is guaranteed — a dropped
      // frame must not leave a phantom message + spinner (issue #474).
      const delivered = connection.send({
        command: "slash", text: content, session_id: getSessionId(),
        client_msg_id: newClientMsgId(), durable: true,
      });
      if (!delivered) return;
      const el = appendMessage("user");
      setUserBody(el.querySelector(".body"), content);
      clearInput();
      skillPick = null; renderSkillChip(); closeSlash();
      queueMicrotask(updateComposerMode);
      if (!inProgressMsg) inProgressMsg = appendMessage("assistant", true);
      updateComposerMode();
      return;
    }
    if (feat.eagerIngest && pendingIngest(staged)) {
      // A document is still being analyzed — pulse the chips instead of
      // sending; the card frame will land shortly and unblock.
      stagedEl.classList.add("cu-waiting");
      setTimeout(() => stagedEl.classList.remove("cu-waiting"), 900);
      return;
    }
    const wire = feat.eagerIngest
      ? toWireAttachments(staged)
      : {
          stagedFiles: [],
          inline: staged.map((a) => ({
            filename: a.filename, mime_type: a.mime_type, data: a.data,
          })),
        };
    const delivered = connection.send({
      content, session_id: getSessionId(),
      client_msg_id: newClientMsgId(), durable: true,
      attachments: wire.inline.length ? wire.inline : null,
      staged_files: wire.stagedFiles.length ? wire.stagedFiles : null,
    });
    if (!delivered) return;
    const el = appendMessage("user");
    el.querySelector(".body").textContent = content;
    renderAttachments(el, staged.map((a) => ({ filename: a.filename })));
    clearInput();
    skillPick = null; renderSkillChip(); closeSlash();
    queueMicrotask(updateComposerMode);
    staged = [];
    renderStaged();
    if (!inProgressMsg) inProgressMsg = appendMessage("assistant", true);
    updateComposerMode();
  }

  function interrupt() {
    if (!inProgressMsg || !agentOnline || !connection.isOpen()) return;
    connection.send({ command: "interrupt", session_id: getSessionId() });
    inProgressMsg.classList.add("stopping");
    sendBtn.dataset.mode = "send";
    sendBtn.textContent = "↑"; sendBtn.title = "Send";
    sendBtn.setAttribute("aria-label", "Send");
  }

  // === Attachments staging ===
  function bytesToBase64(bytes) {
    const CHUNK = 0x8000;
    let binary = "";
    for (let i = 0; i < bytes.length; i += CHUNK) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
    }
    return btoa(binary);
  }

  async function stageFile(file) {
    const ext = (file.name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
    const isImg = file.type.startsWith("image/");
    const isPdf = file.type === "application/pdf" || ext === ".pdf";
    const isDocx = file.type === DOCX_MIME || ext === ".docx";
    const isXlsx = file.type === XLSX_MIME || ext === ".xlsx";
    const isText = !isImg && !isPdf && !isDocx && !isXlsx && (
      file.type.startsWith("text/") || file.type === "application/json" || TEXT_EXTS.includes(ext)
    );
    if (isImg && !IMAGE_MIMES.includes(file.type)) { alert(`Unsupported image type: ${file.type}`); return; }
    if (!isImg && !isPdf && !isDocx && !isXlsx && !isText) {
      alert(`Unsupported file type: ${file.name}\nSupported: images (png/jpg/gif/webp), PDF, DOCX, XLSX, and text formats.`);
      return;
    }
    if (isImg && file.size > MAX_IMAGE) { alert("Image > 5 MB"); return; }
    if (isPdf && file.size > MAX_PDF) { alert("PDF > 10 MB"); return; }
    if (isDocx && file.size > MAX_DOCX) { alert("DOCX > 10 MB"); return; }
    if (isXlsx && file.size > MAX_XLSX) { alert("XLSX > 10 MB"); return; }
    if (isText && file.size > MAX_TEXT) { alert("Text > 256 KB"); return; }
    const totalAfter = staged.reduce((s, a) => s + a.size, 0) + file.size;
    if (totalAfter > MAX_TOTAL) { alert("Total > 20 MB"); return; }
    const buf = await file.arrayBuffer();
    const entry = {
      filename: file.name,
      mime_type: isXlsx ? XLSX_MIME : (file.type || "application/octet-stream"),
      data: bytesToBase64(new Uint8Array(buf)),
      size: file.size,
      status: "staging",
    };
    staged.push(entry);
    if (feat.eagerIngest) uploadEntry(entry);
    renderStaged();
  }

  // Eager upload: bytes leave the browser at attach time so document
  // ingestion runs while the user is still typing. An undeliverable upload
  // degrades to the pre-ingestion inline path — never blocks composing.
  function uploadEntry(entry) {
    beginUpload(entry, newClientMsgId());
    const delivered = connection.send({
      command: "upload",
      upload_id: entry.uploadId,
      session_id: getSessionId(),
      attachments: [{
        filename: entry.filename, mime_type: entry.mime_type, data: entry.data,
      }],
    });
    if (!delivered) markUploadUndeliverable(entry);
  }

  function renderStaged() {
    queueMicrotask(updateComposerMode);
    stagedEl.innerHTML = "";
    staged.forEach((a, i) => {
      const chip = document.createElement("span");
      const analyzing = feat.eagerIngest && a.status && a.status !== "ready";
      chip.className = "attachment" + (analyzing ? " analyzing" : "");
      const icon = analyzing ? "⏳" : a.error ? "⚠️" : "📎";
      const note = analyzing ? " (analyzing…)" : "";
      chip.textContent = `${icon} ${a.filename}${note} ✕`;
      if (a.error) chip.title = a.error;
      chip.onclick = () => { staged.splice(i, 1); renderStaged(); };
      stagedEl.appendChild(chip);
    });
  }

  // === Composer behavior ===
  function autosizeInput() {
    if (composerEl.classList.contains("collapsed")) return;
    inputEl.style.height = "auto";
    inputEl.style.height = Math.min(Math.max(inputEl.scrollHeight, 40), window.innerHeight * 0.3) + "px";
  }
  // After a send the box goes back to one line: the height set for the long text must not outlive it (#817).
  function clearInput() { inputEl.value = ""; autosizeInput(); }
  function setCollapsed(collapsed) {
    composerEl.classList.toggle("collapsed", collapsed);
    collapseHandle.textContent = collapsed ? "⌃" : "⌄";
    collapseHandle.title = collapsed ? "Expand input" : "Collapse input";
    collapseHandle.setAttribute("aria-label", collapseHandle.title);
    if (!collapsed) { inputEl.style.height = ""; autosizeInput(); }
  }

  // === Wiring ===
  sendBtn.onclick = () => { if (sendBtn.dataset.mode === "stop") interrupt(); else send(); };
  inputEl.addEventListener("keydown", (e) => {
    if (slashKey(e)) return;
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
  });
  const narrow = window.matchMedia("(max-width: 30rem)");
  // The placeholder is where a person learns skills exist without opening the menu.
  const setPlaceholder = () => {
    inputEl.placeholder = skillPick ? "Add what you want it to do"
      : (feat.skills ? (narrow.matches ? "Type / for skills" : "Message Curunir, or type / for skills")
        : (narrow.matches ? "Message" : "Message Curunir"));
  };
  setPlaceholder(); narrow.addEventListener("change", setPlaceholder);
  inputEl.addEventListener("input", () => { autosizeInput(); updateComposerMode(); updateSlash(); });
  inputEl.addEventListener("blur", () => { setTimeout(closeSlash, 0); });
  collapseHandle.addEventListener("click", () => setCollapsed(!composerEl.classList.contains("collapsed")));
  inputEl.addEventListener("focus", () => { if (composerEl.classList.contains("collapsed")) setCollapsed(false); });

  // Esc: close the plus menu if open (the "/" list handles its own Esc), else interrupt an in-flight turn.
  function onKeydown(e) {
    if (e.key !== "Escape") return;
    if (addMenu && !addMenu.hidden) { e.preventDefault(); closeAddMenu(true); return; }
    if (inProgressMsg) { e.preventDefault(); interrupt(); }
  }
  document.addEventListener("keydown", onKeydown);

  // Attachments: picker + drag/drop + paste.
  const dndHandlers = [];
  if (feat.attachments) {
    if (addMenu) {
      attachBtn.onclick = () => (addMenu.hidden ? openAddMenu() : closeAddMenu(false));
      addMenu.addEventListener("click", (e) => {
        const act = e.target.closest("button")?.dataset.act;
        if (!act) return;
        closeAddMenu(false);
        if (act === "attach") fileInput.click();
        else { fillComposer("/"); }
      });
      addMenu.addEventListener("keydown", (e) => {
        const items = [...addMenu.querySelectorAll("button")], i = items.indexOf(document.activeElement);
        if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length].focus(); }
        else if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
        else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeAddMenu(true); }
        else if (e.key === "Tab") closeAddMenu(false);
      });
      document.addEventListener("pointerdown", (e) => { if (!addMenu.hidden && !addMenu.contains(e.target) && !attachBtn.contains(e.target)) closeAddMenu(false); });
    } else attachBtn.onclick = () => fileInput.click();
    fileInput.onchange = async () => {
      for (const f of fileInput.files) await stageFile(f);
      fileInput.value = "";
    };
    const isFileDrag = (e) => e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files");
    const onDragEnter = (e) => { if (!isFileDrag(e)) return; dragDepth++; container.classList.add("dragging"); };
    const onDragLeave = (e) => { if (!isFileDrag(e)) return; dragDepth = Math.max(0, dragDepth - 1); if (dragDepth === 0) container.classList.remove("dragging"); };
    const onDragOver = (e) => { if (isFileDrag(e)) e.preventDefault(); };
    const onDrop = async (e) => {
      if (!isFileDrag(e)) return;
      e.preventDefault(); dragDepth = 0; container.classList.remove("dragging");
      for (const f of e.dataTransfer.files) await stageFile(f);
      inputEl.focus();
    };
    container.addEventListener("dragenter", onDragEnter);
    container.addEventListener("dragleave", onDragLeave);
    container.addEventListener("dragover", onDragOver);
    container.addEventListener("drop", onDrop);
    dndHandlers.push(["dragenter", onDragEnter], ["dragleave", onDragLeave], ["dragover", onDragOver], ["drop", onDrop]);
    inputEl.addEventListener("paste", async (e) => {
      const items = e.clipboardData?.items || [];
      const files = [];
      for (const it of items) { if (it.kind === "file") { const f = it.getAsFile(); if (f) files.push(f); } }
      if (!files.length) return;
      e.preventDefault();
      for (const f of files) await stageFile(f);
    });
  }

  function rebind(/* sessionId is read live via getSessionId */) {
    messagesEl.innerHTML = "";
    inProgressMsg = null; historyAssistant = null;
    bootstrap();
  }

  function destroy() {
    document.removeEventListener("keydown", onKeydown);
    for (const [type, fn] of dndHandlers) container.removeEventListener(type, fn);
    container.innerHTML = "";
  }

  // Initial paint: show the "Connecting…" overlay and disable the composer
  // until the agent's first agent_status frame flips us online.
  setStatus("reconnecting");

  return { handleFrame, setStatus, bootstrap, rebind, destroy };
}

// === Global singletons shared across instances ===
function ensurePrintDoc() {
  if (!document.getElementById("cu-print-doc")) {
    const d = document.createElement("div");
    d.id = "cu-print-doc";
    d.setAttribute("aria-hidden", "true");
    document.body.appendChild(d);
  }
}

function escapeHtml(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
