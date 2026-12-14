// Voice screen helpers (#617): node tests/js/test_voice_screen.mjs
import { createRequire } from "node:module";
import assert from "node:assert/strict";
const require = createRequire(import.meta.url);
const { foldCaption, timingLine, playbackDone, waitStage, settleView, resumeOnBeat, resumedWait } = require("../../portal/static/voice/screen.js");

// captions fold like the chat does
let c = foldCaption(null, { delta: true, content: "Two things", segment: 0 });
c = foldCaption(c, { delta: true, content: ". A 9 o'clock", segment: 0 });
assert.equal(c.text, "Two things. A 9 o'clock");
c = foldCaption(c, { delta: true, content: "Done.", segment: 1 });  // after a tool round
assert.equal(c.text, "Two things. A 9 o'clock Done.");
c = foldCaption(c, { final: true, content: "Done, moved it." });
assert.deepEqual(c, { text: "Done, moved it.", segment: null });
assert.equal(foldCaption({ text: "Partial", segment: 0 }, { final: true, content: "(interrupted)" }).text, "Partial");
assert.equal(foldCaption({ text: "x", segment: 0 }, { tool_calls: ["Read a.py"], final: false }).text, "x");

// timings
assert.deepEqual(timingLine(1420, { transcript: 510, first_text_delta: 930, first_audio_chunk_sent: 1210, audio_final: 4000 }),
  ["you stopped → first audio 1.4 s", "transcript 0.5 · first text 0.9 · first audio sent 1.2 s after speech end"]);
assert.deepEqual(timingLine(undefined, {}), []);
assert.deepEqual(timingLine(800, null), ["you stopped → first audio 0.8 s"]);
// speaking lasts until the last slice has played, not until synthesis ended
assert.equal(playbackDone({ closed: false, lastDataSeq: 7, playedSeq: 7 }), false);
assert.equal(playbackDone({ closed: true, lastDataSeq: 7, playedSeq: 2 }), false);
assert.equal(playbackDone({ closed: true, lastDataSeq: 7, playedSeq: 7 }), true);
assert.equal(playbackDone({ closed: true, lastDataSeq: 0, playedSeq: 0 }), true);  // a reply with no audio at all
console.log("voice screen tests ok");
// How long a reply has been awaited (the beat is the agent's "thinking" signal)
assert.equal(waitStage({ elapsedMs: 5000 }), "working");
assert.equal(waitStage({ elapsedMs: 29999 }), "working");
assert.equal(waitStage({ elapsedMs: 30000 }), "slow");
assert.equal(waitStage({ elapsedMs: 120000, beatSeen: true, sinceBeatMs: 3000 }), "slow");   // still neutral: the agent is working
assert.equal(waitStage({ elapsedMs: 180000, beatSeen: true, sinceBeatMs: 3000 }), "long");   // a prompt, not an error
assert.equal(waitStage({ elapsedMs: 20000, beatSeen: true, sinceBeatMs: 15001 }), "stalled"); // the signal stopped
assert.equal(waitStage({ elapsedMs: 20000, beatSeen: true, sinceBeatMs: 15000 }), "working");
assert.equal(waitStage({ elapsedMs: 100000, beatSeen: false }), "slow");                      // no signal ever: not red early
assert.equal(waitStage({ elapsedMs: 180000, beatSeen: false }), "stalled");                  // no signal and 3 minutes
assert.equal(waitStage(), "working");

// After the first spoken line (#807): the worker's "ready" comes when the speaker stops, not when the turn ends.
assert.equal(settleView({ inTurn: true, sinceBeatMs: 2000 }), "waiting");    // the beat is fresh: still working
assert.equal(settleView({ inTurn: true, sinceBeatMs: 6000 }), "waiting");
assert.equal(settleView({ inTurn: true, sinceBeatMs: 6001 }), "ready");      // the beat stopped: the turn is over
assert.equal(settleView({ inTurn: true }), "ready");                          // no beat ever seen
assert.equal(settleView({ inTurn: false, sinceBeatMs: 1000 }), "ready");     // the person stopped or interrupted
assert.equal(settleView(), "ready");
assert.equal(resumeOnBeat({ inTurn: true, viewKind: "ready" }), true);        // a beat on Ready brings the waiting view back
assert.equal(resumeOnBeat({ inTurn: false, viewKind: "ready" }), false);      // after Stop or Interrupt a late beat does not
assert.equal(resumeOnBeat({ inTurn: true, viewKind: "listening" }), false);   // never over the person talking
assert.equal(resumeOnBeat({ inTurn: true, viewKind: "speaking" }), false);
assert.deepEqual(resumedWait({ clock: "12 s" }), {
  state: "Still working",
  sub: "The agent said its first line and is still working. The answer will be spoken when it is ready. 12 s so far.",
});
assert.ok(resumedWait({ clock: "40 s", slow: true }).sub.endsWith("Some answers take a minute or more."));
console.log("voice screen tests ok (waiting after a first line)");
