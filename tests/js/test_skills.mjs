import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const { slashQuery, filterSkills } = await import(path.resolve(here, "../../portal/static/chat/skills.js"));

// What opens the list.
assert.equal(slashQuery("/"), "");
assert.equal(slashQuery("/Su"), "su");
assert.equal(slashQuery("/summarise "), null);      // a space: the name is done
assert.equal(slashQuery("hello /"), null);          // only at the start
assert.equal(slashQuery(""), null);
assert.equal(slashQuery(undefined), null);

const skills = [
  { name: "summarise", display_name: "Summarise a document", summary: "Reads a file and gives the short version" },
  { name: "plan-week", display_name: "Plan my week", summary: "Looks at the calendar" },
];
const cmds = [{ label: "Help", command: "/help" }, { label: "Profile", command: "/profile" }];
const names = (rows) => rows.map((r) => (r.skill ? r.skill.name : r.cmd.command));

assert.deepEqual(names(filterSkills(skills, cmds, "")), ["summarise", "plan-week", "/help", "/profile"]);
assert.deepEqual(names(filterSkills(skills, cmds, "pla")), ["plan-week"]);
assert.deepEqual(names(filterSkills(skills, cmds, "calendar")), ["plan-week"]);   // the summary counts
assert.deepEqual(names(filterSkills(skills, cmds, "PRO")), ["/profile"]);          // case does not matter
assert.deepEqual(names(filterSkills(skills, cmds, "zzz")), []);
assert.deepEqual(names(filterSkills(null, null, "")), []);
console.log("ok test_skills");
