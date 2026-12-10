import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const { parseSharedFact, cardKey, confirmCommand, dismissCommand } =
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

// What is not drawn: a retire (not built), a missing id or agent, an empty or huge text, another type.
assert.equal(parseSharedFact({ ...frame, action: "retire" }), null);
assert.equal(parseSharedFact({ ...frame, proposal_id: "12" }), null);
assert.equal(parseSharedFact({ ...frame, proposal_id: undefined }), null);
assert.equal(parseSharedFact({ ...frame, agent: "" }), null);
assert.equal(parseSharedFact({ ...frame, text: "   " }), null);
assert.equal(parseSharedFact({ ...frame, text: "x".repeat(1001) }), null);
assert.equal(parseSharedFact({ ...frame, type: "document_card" }), null);
assert.equal(parseSharedFact(null), null);
assert.equal(parseSharedFact({ ...frame, action: undefined }).proposalId, 12); // action defaults to add
console.log("ok test_shared_fact");
