import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const { hasCard, parseSharedFact, cardKey, confirmCommand, dismissCommand } =
  await import(path.resolve(here, "../../portal/static/chat/shared_fact.js"));

const frame = { type: "confirm_shared_fact", session_id: "s1", agent: "scout", proposal_id: 12, text: "Prefers short answers.", action: "add" };
const fact = parseSharedFact(frame);
assert.deepEqual(fact, { agent: "scout", proposalId: 12, text: "Prefers short answers.", sessionId: "s1" });
assert.equal(cardKey(fact), "scout#12");

// A confirmation carries the text byte for byte, including odd whitespace and markup.
const odd = { ...frame, text: "  <b>x</b>  é‮ " };
assert.equal(parseSharedFact(odd).text, "  <b>x</b>  é‮ ");
assert.deepEqual(confirmCommand(parseSharedFact(odd), "s1"),
  { command: "confirm_shared_fact", session_id: "s1", agent: "scout", proposal_id: 12, text: "  <b>x</b>  é‮ " });
assert.deepEqual(dismissCommand(fact, "s1"),
  { command: "dismiss_shared_fact", session_id: "s1", agent: "scout", proposal_id: 12 });

// A one-agent server leaves the agent out: the card is drawn and the commands carry no agent.
const solo = parseSharedFact({ ...frame, agent: undefined });
assert.equal(solo.agent, "");
assert.equal(cardKey(solo), "#12");
assert.deepEqual(confirmCommand(solo, "s1"), { command: "confirm_shared_fact", session_id: "s1", proposal_id: 12, text: "Prefers short answers." });
assert.deepEqual(dismissCommand(solo, "s1"), { command: "dismiss_shared_fact", session_id: "s1", proposal_id: 12 });

// What is not drawn: a retire (not built), a missing id or agent, an empty or huge text, another type.
assert.equal(parseSharedFact({ ...frame, action: "retire" }), null);
assert.equal(parseSharedFact({ ...frame, proposal_id: "12" }), null);
assert.equal(parseSharedFact({ ...frame, proposal_id: undefined }), null);
assert.equal(parseSharedFact({ ...frame, text: "   " }), null);
assert.equal(parseSharedFact({ ...frame, text: "x".repeat(1001) }), null);
assert.equal(parseSharedFact({ ...frame, type: "document_card" }), null);
assert.equal(parseSharedFact(null), null);
assert.equal(parseSharedFact({ ...frame, action: undefined }).proposalId, 12); // action defaults to add

// Draw, clear, draw: the list is the record, not a set that outlives it.
const list = { nodes: [], querySelectorAll() { return this.nodes; } };
const key = cardKey(fact);
assert.equal(hasCard(list, key), false);
list.nodes.push({ dataset: { key } });
assert.equal(hasCard(list, key), true);            // a repeat while the card is there: skipped
assert.equal(hasCard(list, "scout#13"), false);
list.nodes.length = 0;                              // history_snapshot or a session switch clears the list
assert.equal(hasCard(list, key), false);           // a resend now draws again
console.log("ok test_shared_fact");
