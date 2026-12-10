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
import { relativeTime } from "./time.js";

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

// Where a conversation came from, in plain words: "local_web" is the console page.
export function channelWord(channel) {
  if (!channel) return "";
  if (channel === "local_web") return "Console";
  const w = String(channel).replace(/_/g, " ");
  return w.charAt(0).toUpperCase() + w.slice(1);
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
//   onRender(open)       optional: after every draw, with the open conversation's row data or null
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

  function notifyRender() {
    if (!opts.onRender) return;
    const id = opts.getSessionId();
    const c = conversations.find((x) => x.session_id === id);
    const held = c && pendingRenames.get(c.session_id);
    opts.onRender(c ? { ...c, title: (held && held.title) || c.title || "New conversation" } : null);
  }

  // The "more" menu of a row: Rename, Delete. One at a time; Escape or a click elsewhere closes it
  // and gives the focus back to its button; the arrow keys move between the two items.
  let menuEl = null, menuOwner = null;
  function closeMenu(refocus) {
    if (!menuEl) return;
    menuEl.remove();
    if (menuOwner) { menuOwner.setAttribute("aria-expanded", "false"); if (refocus) menuOwner.focus(); }
    menuEl = menuOwner = null;
    document.removeEventListener("pointerdown", onDocPointer, true);
  }
  function onDocPointer(e) { if (menuEl && !menuEl.contains(e.target) && e.target !== menuOwner) closeMenu(false); }
  function openMenu(c, row, btn) {
    const same = menuOwner === btn;
    closeMenu(false);
    if (same) return;
    menuEl = document.createElement("div");
    menuEl.className = "conv-menu"; menuEl.setAttribute("role", "menu");
    const item = (label, cls, fn) => {
      const b = document.createElement("button");
      b.type = "button"; b.setAttribute("role", "menuitem"); b.className = "conv-menu-item " + cls; b.textContent = label;
      b.addEventListener("click", (e) => { e.stopPropagation(); closeMenu(false); fn(); });
      menuEl.appendChild(b);
      return b;
    };
    const first = item("Rename", "", () => startRename(c, row));
    item("Delete\u2026", "danger", () => remove(c.session_id));
    menuEl.addEventListener("keydown", (e) => {
      const items = [...menuEl.querySelectorAll("button")];
      const i = items.indexOf(document.activeElement);
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeMenu(true); }   // not also the drawer
      else if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length].focus(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
      else if (e.key === "Tab") closeMenu(false);
    });
    row.appendChild(menuEl);
    // Fixed, not inside the scrolling list: the last rows' menus must not be clipped. Under the
    // button, or above it when there is no room below.
    const r = btn.getBoundingClientRect(), h = menuEl.offsetHeight, w = menuEl.offsetWidth;
    menuEl.style.left = Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8)) + "px";
    menuEl.style.top = (r.bottom + h + 8 > window.innerHeight ? Math.max(8, r.top - h - 4) : r.bottom + 4) + "px";
    menuOwner = btn; btn.setAttribute("aria-expanded", "true");
    document.addEventListener("pointerdown", onDocPointer, true);
    first.focus();
  }

  function render() {
    if (renaming) return;
    // Whatever is open is read: this covers every path that changes the session.
    if (markRead(unread, opts.getSessionId()) && opts.onRead) opts.onRead();
    closeMenu(false);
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
      notifyRender();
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
        '<button type="button" class="conv-title"><span class="conv-name"></span><small class="conv-sub"><span class="conv-channel"></span><span class="conv-ago"></span></small></button>' +
        '<button type="button" class="conv-more" aria-haspopup="menu" aria-expanded="false">\u22ef</button>';
      const held = pendingRenames.get(c.session_id);
      const title = (held && held.title) || c.title || "New conversation";
      const titleBtn = row.querySelector(".conv-title");
      row.querySelector(".conv-name").textContent = title;
      titleBtn.title = title;                          // the whole title on hover
      const chEl = row.querySelector(".conv-channel");
      const word = c.channel && c.channel !== opts.hiddenChannel ? channelWord(c.channel) : "";
      if (word) chEl.textContent = word; else chEl.remove();
      const ago = relativeTime(c.updated_at);
      const agoEl = row.querySelector(".conv-ago");
      agoEl.textContent = (word && ago ? " \u00b7 " : "") + ago;
      const moreBtn = row.querySelector(".conv-more");
      moreBtn.setAttribute("aria-label", "More actions for " + title);
      row.addEventListener("click", () => { if (opts.beforeOpen) opts.beforeOpen(); switchTo(c.session_id); });
      moreBtn.addEventListener("click", (e) => { e.stopPropagation(); openMenu(c, row, moreBtn); });
      listEl.appendChild(row);
    }
    notifyRender();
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
