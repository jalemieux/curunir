// The fold's log and labels (portal/static/chat/work.js).
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const { newWorkLog, addThinking, addText, addStep, stepCount, workLabel, workPlainText } =
  await import(path.resolve(here, "../../portal/static/chat/work.js"));

// events keep their order; thinking pieces join; blank text is ignored
const log = newWorkLog();
addThinking(log, "Read "); addThinking(log, "first.");
addText(log, "I will read it."); addText(log, "   ");
addStep(log, "read schedules"); addText(log, "Now the edit."); addStep(log, "edit schedule");
assert.deepEqual(log.events.map((e) => e.k), ["think", "text", "step", "text", "step"]);
assert.equal(log.events[0].text, "Read first.");
assert.equal(stepCount(log), 2);

// live labels: steps count up; thinking alone says Thinking; nothing yet says Working
const live = newWorkLog();
assert.equal(workLabel(live, true), "Working");
live.thinkSince = 1;
assert.equal(workLabel(live, true), "Thinking…");
addStep(live, "a");
assert.equal(workLabel(live, true), "Working, 1 step");
addStep(live, "b");
assert.equal(workLabel(live, true), "Working, 2 steps");

// done labels
const done = newWorkLog();
addStep(done, "a"); addStep(done, "b");
done.startedAt = 1000; done.endedAt = 41000;
assert.equal(workLabel(done, false), "Worked for 40 s · 2 steps");
done.endedAt = 1000 + 125000;
assert.equal(workLabel(done, false), "Worked for 2 min 5 s · 2 steps");
done.endedAt = 1400;
assert.equal(workLabel(done, false), "Worked briefly · 2 steps");
// a reloaded chat has no times: the steps still show
done.startedAt = null; done.endedAt = null;
assert.equal(workLabel(done, false), "Worked · 2 steps");
// no steps: thinking keeps its own wording, and nothing gives no line
const think = newWorkLog(); addThinking(think, "hm"); think.thinkMs = 9000;
assert.equal(workLabel(think, false), "Thought for 9 s");
assert.equal(workLabel(newWorkLog(), false), "");
// Copy of an open fold: what the reader sees, in order, as markdown
assert.equal(workPlainText(log), "Read first.\n\nI will read it.\n\n- \u2713 read schedules\n\nNow the edit.\n\n- \u2713 edit schedule");
console.log("ok test_work");
