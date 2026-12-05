// A lint for the local console page: every function it calls by a bare name must be defined in
// its module script, imported, or a known global. The sidebar code moved to conversations.js
// once and took relativeTime with it; the Artifacts list broke with "relativeTime is not defined"
// and no test noticed. This catches that kind of break.
//
//   node tests/js/test_console_page_names.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const GLOBALS = new Set(`if for while switch catch function return typeof await new async fetch alert confirm
  setTimeout clearTimeout setInterval requestAnimationFrame queueMicrotask encodeURIComponent
  decodeURIComponent parseInt parseFloat isNaN String Number Boolean Array Object Date Math JSON Promise
  Map Set URL URLSearchParams Error RegExp Symbol WeakMap Uint8Array structuredClone getComputedStyle
  atob btoa var addEventListener getSessionId Blob`.split(/\s+/));

for (const page of ["src/local_ui/static/index.html", "portal/static/index.html"]) {
  const html = readFileSync(path.resolve(here, "../..", page), "utf8");
  const m = html.match(/<script type="module">([\s\S]*?)<\/script>/);
  assert.ok(m, `${page}: no module script`);
  const js = m[1];
  const defined = new Set();
  for (const x of js.matchAll(/\bfunction\s+([A-Za-z_$][\w$]*)/g)) defined.add(x[1]);
  for (const x of js.matchAll(/\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)/g)) defined.add(x[1]);
  for (const x of js.matchAll(/\b(?:const|let|var)\s*\{([^}]*)\}/g)) for (const n of x[1].split(",")) defined.add(n.split(":").pop().trim());
  for (const x of js.matchAll(/import\s*\{([^}]*)\}/g)) for (const n of x[1].split(",")) defined.add(n.trim().split(/\s+as\s+/).pop());
  for (const x of js.matchAll(/^\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{/gm)) defined.add(x[1]);   // method shorthand
  for (const x of js.matchAll(/\(\s*([A-Za-z_$][\w$,\s]*)\)\s*=>/g)) for (const n of x[1].split(",")) defined.add(n.trim());
  for (const x of js.matchAll(/\b([A-Za-z_$][\w$]*)\s*=>/g)) defined.add(x[1]);
  for (const x of js.matchAll(/function\s*[\w$]*\s*\(([^)]*)\)/g)) for (const n of x[1].split(",")) defined.add(n.trim().split("=")[0].trim());
  const calls = new Set();
  for (const x of js.matchAll(/(?<![\w$.])([A-Za-z_$][\w$]*)\(/g)) calls.add(x[1]);
  const missing = [...calls].filter((c) => !defined.has(c) && !GLOBALS.has(c));
  assert.deepEqual(missing, [], `${page} calls names that are not defined: ${missing.join(", ")}`);
}
console.log("ok test_console_page_names");
