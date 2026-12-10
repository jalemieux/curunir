// convGroup: the sidebar's date groups (portal/static/chat/conversations.js).
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const { convGroup, channelWord } = await import(path.resolve(here, "../../portal/static/chat/conversations.js"));

const day = 86400000;
const startToday = new Date(); startToday.setHours(0, 0, 0, 0);
const at = (ms) => new Date(ms).toISOString();

assert.equal(convGroup(at(Date.now())), "Today");
assert.equal(convGroup(at(startToday.getTime() - 1)), "Yesterday");
assert.equal(convGroup(at(startToday.getTime() - day - 1)), "Previous 7 days");
assert.equal(convGroup(at(startToday.getTime() - 7 * day - 1)), "Older");
assert.equal(convGroup("not a date"), "Older");
assert.equal(convGroup(undefined), "Older");
assert.equal(channelWord("local_web"), "Console");
assert.equal(channelWord("portal"), "Portal");
assert.equal(channelWord("some_channel"), "Some channel");
assert.equal(channelWord(""), "");
assert.equal(channelWord(undefined), "");
console.log("ok test_conversations");
