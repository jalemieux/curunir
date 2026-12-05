// The Thinking setting's wording and store (portal/static/chat/thinking.js).
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const { chipText, unsupportedText, levelName, createThinkingStore } =
  await import(path.resolve(here, "../../portal/static/chat/thinking.js"));

const on = { level: "medium", supported: true, model: "GLM-5", default: null };
assert.equal(levelName(null), "Model default");
assert.equal(chipText(on), "Thinking: Medium");
assert.equal(chipText({ ...on, level: null }), "Thinking: Model default");
assert.equal(chipText({ ...on, supported: false }), "Thinking: Not available");
assert.equal(unsupportedText({ ...on, supported: false }),
  "Thinking is not available for GLM-5 in Curunir yet. Your choice, Medium, is kept and comes back when you switch to a model it works with.");
assert.equal(unsupportedText({ level: null, supported: false }), "Thinking is not available for the current model in Curunir yet.");

// optimistic save; a failed save puts the old choice back and says why
let fail = false;
const store = createThinkingStore({
  load: async () => on,
  save: async (level) => { if (fail) throw new Error("no"); return { ...on, level }; },
});
await store.refresh();
const seen = [];
store.subscribe(() => seen.push(store.state.level));
await store.set("low");
assert.equal(store.state.level, "low");
assert.equal(store.saved, true);
assert.deepEqual(seen.slice(0, 1), ["low"]);        // shown before the save returns
fail = true;
await store.set("high");
assert.equal(store.state.level, "low");
assert.match(store.error, /Could not save: no/);
// a model that ignores thinking is never written
await store.refresh();
store.refresh = null;
const un = createThinkingStore({ load: async () => ({ ...on, supported: false }), save: async () => { throw new Error("must not save"); } });
await un.refresh(); await un.set("high");
assert.equal(un.state.level, "medium");
console.log("ok test_thinking");
