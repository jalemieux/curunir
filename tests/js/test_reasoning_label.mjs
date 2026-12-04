// thoughtLabel: the reasoning line's wording (portal/static/chat/chat.js).
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
globalThis.window = globalThis;
const { thoughtLabel } = await import(path.resolve(here, "../../portal/static/chat/chat.js"));

assert.equal(thoughtLabel(200), "Thought for a moment");
assert.equal(thoughtLabel(9000), "Thought for 9 s");
assert.equal(thoughtLabel(59600), "Thought for 1 min 0 s");
assert.equal(thoughtLabel(65000), "Thought for 1 min 5 s");
console.log("ok test_reasoning_label");
