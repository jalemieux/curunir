// work.js — the fold that holds what the agent did before it answered.
//
// One line above the answer: "Working, 2 steps" while the turn runs, "Worked for 40 s · 2
// steps" after. It opens to show, in order, the model's thinking, the text it wrote before
// each tool step, and the steps. The answer is the last stretch of text, outside the fold.
// A turn with no tool step has no "Working" line: thinking alone keeps "Thought for N s".
//
// The pure parts (the log, the labels) are tested under node (tests/js/test_work.mjs). The
// DOM part takes a `renderMd` function from the host so this file reads no global.
// Model text goes in with textContent, or through the host's sanitising renderMd.

export function newWorkLog() {
  return { events: [], thinkMs: 0, thinkSince: null, startedAt: null, endedAt: null };
}

// Thinking arrives in pieces: extend the last thinking event if it is the last event.
export function addThinking(log, chunk) {
  const last = log.events[log.events.length - 1];
  if (last && last.k === "think") last.text += chunk;
  else log.events.push({ k: "think", text: chunk });
}
export function addText(log, text) {
  if (text && text.trim()) log.events.push({ k: "text", text });
}
export function addStep(log, line) { log.events.push({ k: "step", text: line }); }

export function stepCount(log) { return log.events.filter((e) => e.k === "step").length; }
export function hasThinking(log) { return log.events.some((e) => e.k === "think"); }

function plural(n) { return n === 1 ? "1 step" : `${n} steps`; }

// "Thought for 9 s", the wording the reasoning line already had.
export function thoughtLabel(ms) {
  const s = Math.round(ms / 1000);
  if (s < 1) return "Thought for a moment";
  if (s < 60) return `Thought for ${s} s`;
  return `Thought for ${Math.floor(s / 60)} min ${s % 60} s`;
}

function workedFor(ms) {
  const s = Math.round(ms / 1000);
  if (s < 1) return "Worked briefly";
  if (s < 60) return `Worked for ${s} s`;
  return `Worked for ${Math.floor(s / 60)} min ${s % 60} s`;
}

// The line's words, or "" when there is no line to show.
//   live:   steps -> "Working, N steps"; thinking only -> "Thinking…"; nothing yet -> "Working"
//   done:   steps -> "Worked for N s · N steps" ("Worked · N steps" when the time is unknown,
//           as after a reload); thinking only -> "Thought for N s"; nothing -> ""
export function workLabel(log, live) {
  const n = stepCount(log);
  if (live) {
    if (n) return `Working, ${plural(n)}`;
    return log.thinkSince !== null ? "Thinking…" : "Working";
  }
  if (n) {
    return log.startedAt && log.endedAt
      ? `${workedFor(log.endedAt - log.startedAt)} · ${plural(n)}`
      : `Worked · ${plural(n)}`;
  }
  return hasThinking(log) ? thoughtLabel(log.thinkMs) : "";
}

// The fold as plain text, for Copy: what the reader opened, in order, as markdown.
export function workPlainText(log) {
  return log.events.map((e) => e.k === "step" ? "- \u2713 " + e.text : e.text).join("\n\n");
}

// The fold's DOM for one assistant message. Returns {thinking, text, step, current, finish}.
export function createWork(msgEl, { renderMd, toStatusLabel, startedAt = Date.now() }) {
  const log = newWorkLog();
  log.startedAt = startedAt;   // null for a reloaded chat: the time was not kept
  const el = document.createElement("details");
  el.className = "work";
  el.innerHTML = '<summary><span class="work-dot" hidden></span><span class="work-label"></span>' +
    '<span class="work-current"></span></summary><div class="work-body"></div>';
  el.hidden = true;
  msgEl.insertBefore(el, msgEl.querySelector(".body"));
  const labelEl = el.querySelector(".work-label");
  const curEl = el.querySelector(".work-current");
  const dot = el.querySelector(".work-dot");
  const bodyEl = el.querySelector(".work-body");
  let live = true;
  let thinkNode = null;   // the text node the current thinking event appends to
  const sections = [];    // the DOM node of each event, in order
  let touched = false;    // the reader opened or closed the fold: leave it alone
  // A click on the line is the reader's choice; leave the fold as they set it. (Not the
  // `toggle` event: it fires later and cannot tell our change from theirs.)
  el.querySelector("summary").addEventListener("click", () => { touched = true; });
  function setOpen(v) { if (touched || el.open === v) return; el.open = v; }

  function paint() {
    const text = workLabel(log, live);
    labelEl.textContent = text;
    el.hidden = !text;
    dot.hidden = !live;
    if (!live) curEl.textContent = "";
    // Nothing to open while the turn runs with no steps and no thinking yet.
    el.classList.toggle("empty", !log.events.length);
  }
  function section(kind, label) {
    const d = document.createElement("div");
    d.className = "wk-" + kind;
    if (label) { const k = document.createElement("div"); k.className = "wk-k"; k.textContent = label; d.appendChild(k); }
    bodyEl.appendChild(d);
    sections.push(d);
    return d;
  }

  const api = {
    log, el,
    isOpen() { return el.open && !el.hidden; },
    thinking(chunk) {
      if (log.thinkSince === null) log.thinkSince = Date.now();
      const last = log.events[log.events.length - 1];
      if (!last || last.k !== "think") { const d = section("think", "Thinking"); thinkNode = document.createTextNode(""); d.appendChild(thinkNode); }
      addThinking(log, chunk);
      thinkNode.appendData(chunk);
      if (!stepCount(log)) setOpen(true);   // thinking alone streams open, as it did before
      paint();
    },
    settleThinking() {
      if (log.thinkSince === null) return;
      log.thinkMs += Date.now() - log.thinkSince;
      log.thinkSince = null;
      paint();
    },
    text(t) {
      if (!t || !t.trim()) return;
      api.settleThinking();
      addText(log, t);
      const d = section("text", "Written before the step");
      const body = document.createElement("div");
      body.className = "wk-md";
      body.innerHTML = renderMd(t);
      d.appendChild(body);
      paint();
    },
    step(line) {
      api.settleThinking();
      addStep(log, line);
      setOpen(false);
      const d = section("step");
      d.textContent = "✓ " + line;
      curEl.textContent = live ? " · " + toStatusLabel(line) : "";
      paint();
    },
    // The turn ended on a step with nothing after it (stopped or failed): the last stretch of
    // text is the answer, so take it back out of the fold. Returns its text, or "".
    takeLastText() {
      let i = log.events.length - 1;
      while (i >= 0 && log.events[i].k !== "text") i--;
      if (i < 0) return "";
      const [ev] = log.events.splice(i, 1);
      const [d] = sections.splice(i, 1);
      if (d) d.remove();
      paint();
      return ev.text;
    },
    // The turn is over (or was cut off): fix the time and the final wording.
    finish() {
      if (!live) return;
      api.settleThinking();
      live = false;
      log.endedAt = log.startedAt === null ? null : Date.now();
      setOpen(false);
      paint();
    },
  };
  paint();
  return api;
}
