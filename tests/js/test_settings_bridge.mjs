import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const { createSettingsBridge } = await import(path.resolve(here, "../../portal/static/chat/settings_bridge.js"));

const body = { level: "low", levels: ["low", "medium", "high"], supported: true, model: "m", default: null };
function make({ delivered = true, waitMs = 20 } = {}) {
  const sent = [];
  const bridge = createSettingsBridge({ send: (f) => { sent.push(f); return delivered; }, getSessionId: () => "s1", waitMs });
  return { sent, bridge };
}
const tick = () => new Promise((r) => setTimeout(r, 0));

// load: one settings_request, resolved by the snapshot (envelope fields stripped)
{
  const { sent, bridge } = make();
  const p = bridge.load();
  await tick();
  assert.deepEqual(sent, [{ type: "settings_request", session_id: "s1" }]);
  assert.equal(bridge.handleFrame({ type: "settings_snapshot", session_id: "s1", agent: "a", ...body }), true);
  assert.deepEqual(await p, body);
}
// save: set_reasoning with the level; a null level is sent as null
{
  const { sent, bridge } = make();
  const p = bridge.save(null);
  await tick();
  assert.deepEqual(sent, [{ type: "set_reasoning", level: null, session_id: "s1" }]);
  bridge.handleFrame({ type: "settings_snapshot", ...body, level: null });
  assert.equal((await p).level, null);
}
// an error in the snapshot rejects with its words, even when the body came along
{
  const { bridge } = make();
  const p = bridge.save("high"); await tick();
  bridge.handleFrame({ type: "settings_snapshot", ...body, error: "could not write settings" });
  await assert.rejects(p, /could not write settings/);
}
// calls run one at a time: the second frame goes out only after the first is answered
{
  const { sent, bridge } = make();
  const a = bridge.load(), b = bridge.save("high");
  await tick();
  assert.equal(sent.length, 1);
  bridge.handleFrame({ type: "settings_snapshot", ...body });
  await a; await tick();
  assert.equal(sent.length, 2);
  bridge.handleFrame({ type: "settings_snapshot", ...body, level: "high" });
  assert.equal((await b).level, "high");
}
// no answer (a container without the frames): the call fails, and a late answer is swallowed
{
  const { bridge } = make({ waitMs: 10 });
  const p = bridge.load();
  await assert.rejects(p, /did not answer/);
  assert.equal(bridge.handleFrame({ type: "settings_snapshot", ...body }), true);
}
// a socket that cannot take the frame fails at once
{
  const { bridge } = make({ delivered: false });
  await assert.rejects(bridge.load(), /Not connected/);
}
// other frames are not its business
{
  const { bridge } = make();
  assert.equal(bridge.handleFrame({ type: "skills_snapshot" }), false);
  assert.equal(bridge.handleFrame({ content: "hi" }), false);
  assert.equal(bridge.handleFrame(null), false);
}
console.log("ok test_settings_bridge");
