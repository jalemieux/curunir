// skills.js: the pure parts of the "/" skills list, so they can be tested without a page.

// The text of an empty-so-far slash command: "/" or "/su" gives "" or "su" (lower-cased);
// anything else (no slash, or a space after the name) gives null, and the list stays closed.
export function slashQuery(value) {
  const m = /^\/(\S*)$/.exec(value || "");
  return m ? m[1].toLowerCase() : null;
}

// The rows for a query: skills whose name, title or summary contains it, then the commands whose
// label or command does. An empty query lists everything.
export function filterSkills(skills, commands, query) {
  const q = (query || "").toLowerCase();
  const has = (v) => String(v || "").toLowerCase().includes(q);
  const rows = [];
  for (const s of skills || []) if (!q || has(s.name) || has(s.display_name) || has(s.summary)) rows.push({ skill: s });
  for (const c of commands || []) if (!q || has(c.label) || has(c.command)) rows.push({ cmd: c });
  return rows;
}
