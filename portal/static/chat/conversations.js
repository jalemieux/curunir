// conversations.js — the conversation sidebar's logic, shared by every host page.
//
// createConversationList(opts) owns the list of conversations (from the server's
// conversations_snapshot frames), search, date groups, unread marks, rename in
// place, delete, and opening or starting a conversation. The host supplies the
// DOM nodes and a few hooks; the module never reads a global, so the console and
// the portal can use the same code.
//
// Titles and channel names are server text: they go in with textContent only.

import { routeUnhandledFrame, markRead, rowClass } from "./sidebar.js";

// Group for a conversation's date: Today, Yesterday, Previous 7 days, Older.
export function convGroup(iso) {
  const t = new Date(iso).getTime();
  if (isNaN(t)) return "Older";
  const start = new Date(); start.setHours(0, 0, 0, 0);
  const day = 86400000;
  if (t >= start.getTime()) return "Today";
  if (t >= start.getTime() - day) return "Yesterday";
  if (t >= start.getTime() - 7 * day) return "Previous 7 days";
  return "Older";
}

// opts:
//   listEl, searchEl     the list container and the search box
//   conn                 the connection (send)
//   getSessionId()       the open conversation's id
//   setSession(id)       make `id` the open conversation (the host remembers it)
//   newId()              a fresh conversation id
//   rebind()             clear the chat pane and load the open conversation
//   beforeOpen()         optional: runs before a row opens a conversation
//   onRead()             optional: the unread set shrank (a host may show a cue)
//   onBackground()       optional: a background conversation finished a turn
//   confirmDelete()      returns true to go ahead with a delete; without it, delete does nothing
//   hiddenChannel        optional: a channel name not worth showing on a row
export function createConversationList(opts) {
  const { listEl, searchEl, conn } = opts;
  let conversations = [];
  const unread = new Map();     // session id -> the agent the frame was stamped with
  let renaming = false;
  // Renames sent but not yet acknowledged: the worker takes `rename` from the same
  // queue as chat turns, so with the agent busy the ack can be late. Until it comes
  // the new title is kept on screen over any list the server sends.
  const pendingRenames = new Map();  // session id -> {title, timer}

  function request() {
    conn.send({ command: "conversations_request", session_id: opts.getSessionId() });
  }

  function settleRename(id) {
    const p = pendingRenames.get(id);
    if (!p) return false;
    clearTimeout(p.timer);
    pendingRenames.delete(id);
    request();
    return true;
  }

  // The ack is an empty final reply for that session. A real turn's reply carries
  // `stats` and a `segment`; the worker's ack carries neither, so a turn of the same
  // chat that happens to end with no text is not mistaken for it.
  function isRenameAck(msg) {
    return !!msg && !msg.type && msg.final === true && msg.content === "" &&
      !(msg.tool_calls && msg.tool_calls.length) && msg.stats == null && msg.segment == null &&
      pendingRenames.has(msg.session_id);
  }

  // Offer every inbound frame here before the chat pane sees it. The worker's ack for a
  // rename is an empty final reply; left alone it would add an empty bubble to the pane.
  // Returns true when the frame was the ack and has been consumed.
  function takeAck(msg) {
    if (!isRenameAck(msg)) return false;
    settleRename(msg.session_id);
    return true;
  }

  // Rename in place: Enter saves, Escape cancels, leaving the box saves. The list
  // is re-drawn after, so a snapshot that arrives while typing waits for the edit to end.
  function startRename(c, row) {
    const old = row.querySelector(".conv-title");
    const input = document.createElement("input");
    input.type = "text"; input.className = "conv-rename-input"; input.maxLength = 120;
    input.value = c.title || ""; input.setAttribute("aria-label", "Conversation name");
    old.replaceWith(input);
    renaming = true;
    let done = false;
    const finish = (save) => {
      if (done) return;
      done = true; renaming = false;
      const name = input.value.trim();
      if (save && name !== (c.title || "")) {
        // An empty name goes back to the derived title: the server restores it, so
        // keep the old one on screen until the list is re-read.
        if (name) c.title = name;
        conn.send({ content: name, command: "rename", session_id: c.session_id });
        const prev = pendingRenames.get(c.session_id);
        if (prev) clearTimeout(prev.timer);
        // If the ack never comes, read the list anyway after 15 s.
        pendingRenames.set(c.session_id, { title: name, timer: setTimeout(() => settleRename(c.session_id), 15000) });
      }
      render();
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      else if (e.key === "Escape") { e.preventDefault(); finish(false); }
    });
    input.addEventListener("blur", () => finish(true));
    input.focus(); input.select();
  }

  function render() {
    if (renaming) return;
    // Whatever is open is read: this covers every path that changes the session.
    if (markRead(unread, opts.getSessionId()) && opts.onRead) opts.onRead();
    listEl.innerHTML = "";
    const q = (searchEl.value || "").trim().toLowerCase();
    const rows = q
      ? conversations.filter((c) => (c.title || "New conversation").toLowerCase().includes(q))
      : conversations;
    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className = "conv-empty";
      empty.textContent = conversations.length ? "No chats match." : "No chats yet.";
      listEl.appendChild(empty);
      return;
    }
    let lastGroup = null;
    for (const c of rows) {
      const g = convGroup(c.updated_at);
      if (g !== lastGroup) {
        lastGroup = g;
        const h = document.createElement("div");
        h.className = "conv-group";
        h.textContent = g;
        listEl.appendChild(h);
      }
      const row = document.createElement("div");
      row.className = rowClass(c, opts.getSessionId(), unread);
      if (row.classList.contains("unread")) row.title = "New reply";
      row.innerHTML =
        '<button type="button" class="conv-title"></button>' +
        '<div class="conv-meta"><span class="conv-channel"></span></div>' +
        '<button type="button" class="conv-ren" title="Rename conversation" aria-label="Rename conversation">✎</button>' +
        '<button class="conv-del" title="Delete conversation" aria-label="Delete conversation">✕</button>';
      const held = pendingRenames.get(c.session_id);
      row.querySelector(".conv-title").textContent = (held && held.title) || c.title || "New conversation";
      const chEl = row.querySelector(".conv-channel");
      if (c.channel && c.channel !== opts.hiddenChannel) chEl.textContent = c.channel; else chEl.remove();
      row.addEventListener("click", () => { if (opts.beforeOpen) opts.beforeOpen(); switchTo(c.session_id); });
      row.querySelector(".conv-ren").addEventListener("click", (e) => { e.stopPropagation(); startRename(c, row); });
      row.querySelector(".conv-del").addEventListener("click", (e) => { e.stopPropagation(); remove(c.session_id); });
      listEl.appendChild(row);
    }
  }

  function switchTo(id) {
    if (id === opts.getSessionId()) return;
    opts.setSession(id);
    // rebind() clears the pane and re-bootstraps (history + skills) for the new session.
    opts.rebind();
    render();
  }

  function startNew() {
    // Mint a fresh id: no `clear`, so the prior conversation is kept and stays in the
    // list. The new one joins it once its first turn completes.
    opts.setSession(opts.newId());
    opts.rebind();
    render();
  }

  function remove(id) {
    if (!opts.confirmDelete || !opts.confirmDelete()) return;  // a delete cannot be undone: no option, no delete
    // `clear` is the server-side delete: it extracts the conversation into memory,
    // then removes the transcript.
    conn.send({ content: "", command: "clear", session_id: id });
    conversations = conversations.filter((c) => c.session_id !== id);
    markRead(unread, id);
    render();
    // Deleting the conversation you are in drops you into a fresh one.
    if (id === opts.getSessionId()) startNew();
  }

  // The host's onUnhandledFrame hook: the list snapshot, and the final reply of a turn
  // in a conversation that is not open (a handoff starts one with no action from the user).
  function handleFrame(msg) {
    return routeUnhandledFrame(msg, {
      unread,
      activeSessionId: opts.getSessionId(),
      onSnapshot: (list) => { conversations = list; render(); },
      onBackgroundFinal: () => { request(); if (opts.onBackground) opts.onBackground(); },
    });
  }

  searchEl.addEventListener("input", render);

  return { render, request, switchTo, startNew, remove, handleFrame, takeAck, unread };
}
