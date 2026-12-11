// The confirmation card for a fact an assistant proposes to share with every assistant (#752).
// The card shows the exact wording and sends the user's yes or no. The model cannot send
// either command, so the card is the only way to approve. Pure helpers here are node-tested
// in tests/js/test_shared_fact.mjs; the card is built with textContent only, never innerHTML.

const MAX_TEXT = 1000; // the service allows about 200; a longer text is not drawn

// The well-formed `confirm_shared_fact` frame as {agent, proposalId, text, sessionId}, or null.
// Only action "add" is drawn: an action this page does not know is ignored, not guessed at.
export function parseSharedFact(msg) {
  if (!msg || msg.type !== "confirm_shared_fact") return null;
  if (msg.action !== undefined && msg.action !== "add") return null;
  const agent = typeof msg.agent === "string" ? msg.agent : ""; // the server leaves it out in a one-agent setup
  const id = msg.proposal_id;
  if (!Number.isInteger(id) || id < 0) return null;
  if (typeof msg.text !== "string" || !msg.text.trim() || msg.text.length > MAX_TEXT) return null;
  return { agent, proposalId: id, text: msg.text, sessionId: typeof msg.session_id === "string" ? msg.session_id : "" };
}

export function cardKey(fact) { return `${fact.agent}#${fact.proposalId}`; }

// Is a card with this key in the list? The wrapper carries it as data-key, so a cleared list holds none.
export function hasCard(container, key) {
  for (const n of container.querySelectorAll("[data-key]")) if (n.dataset.key === key) return true;
  return false;
}

// The user's commands. The text is the frame's text, byte for byte.
export function confirmCommand(fact, sessionId) {
  return { command: "confirm_shared_fact", session_id: sessionId, ...(fact.agent ? { agent: fact.agent } : {}), proposal_id: fact.proposalId, text: fact.text };
}
export function dismissCommand(fact, sessionId) {
  return { command: "dismiss_shared_fact", session_id: sessionId, ...(fact.agent ? { agent: fact.agent } : {}), proposal_id: fact.proposalId };
}

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
}

// Build the card. `send(frame)` returns true when the frame was delivered or kept for sending.
// The result is a normal chat reply from the assistant (saved, or why not), so after Confirm the
// card says "sent" and does not claim "saved".
export function buildSharedFactCard(fact, sessionId, send) {
  const root = el("section", "cu-fact");
  root.setAttribute("role", "group");
  const headId = `cu-fact-h-${Math.random().toString(36).slice(2, 8)}`;
  root.setAttribute("aria-labelledby", headId);
  const head = el("p", "cu-fact-head");
  const title = el("b", null, "Share with every assistant");
  title.id = headId;
  head.append(title, document.createTextNode(" · asked by your assistant"));
  const quote = el("blockquote", "cu-fact-text", fact.text);
  const line = el("p", "cu-fact-line", "Shared with every assistant in this instance.");
  const err = el("p", "cu-fact-err");
  err.setAttribute("role", "alert");
  err.hidden = true;
  const actions = el("div", "cu-fact-actions");
  const ok = el("button", "cu-fact-go", "Confirm");
  const no = el("button", "cu-fact-no", "Cancel");
  ok.type = no.type = "button";
  actions.append(ok, no);
  root.append(head, quote, line, err, actions);

  function fold(mark, strong, rest) {
    const res = el("div", "cu-fact-res");
    res.setAttribute("role", "status");
    res.append(el("span", "cu-fact-mark", mark), el("span", null));
    res.lastChild.append(el("b", null, strong), document.createTextNode(" " + rest + " "), el("q", null, fact.text));
    root.replaceChildren(res);
    root.classList.add("done");
  }
  function failed() {
    err.textContent = "Not sent: the connection is down. Nothing was shared. Try again when it is back.";
    err.hidden = false;
    ok.disabled = no.disabled = false;
  }
  ok.addEventListener("click", () => {
    ok.disabled = no.disabled = true;
    err.hidden = true;
    if (!send(confirmCommand(fact, sessionId))) { failed(); return; }
    fold("✓", "You confirmed.", "Your assistant's reply says whether it was saved:");
  });
  no.addEventListener("click", () => {
    ok.disabled = no.disabled = true;
    err.hidden = true;
    if (!send(dismissCommand(fact, sessionId))) { failed(); return; }
    fold("✕", "Cancelled.", "Not shared:");
  });
  return root;
}
