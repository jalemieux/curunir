// The Artifacts page's pure helpers (portal/static/chat/artifacts.js).
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const { fmtBytes, fileBadge, previewKind } =
  await import(path.resolve(here, "../../portal/static/chat/artifacts.js"));
const { relativeTime } = await import(path.resolve(here, "../../portal/static/chat/time.js"));

assert.equal(fmtBytes(0), "0 B");
assert.equal(fmtBytes(1500), "1.5 KB");
assert.equal(fmtBytes(5 * 1024 * 1024), "5.0 MB");

assert.equal(fileBadge("q3-summary.md", "text/markdown"), "MD");
assert.equal(fileBadge("report.pdf", "application/pdf"), "PDF");
assert.equal(fileBadge("README", "text/plain"), "PLAI");   // no extension: the MIME subtype, four letters
assert.equal(fileBadge("data.parquet", null), "PARQ");

// Only these preview; scripts in a file never run, and html and svg are not previewed at all.
assert.equal(previewKind({ name: "a.png", mime: "image/png", size: 10 }), "image");
assert.equal(previewKind({ name: "a.webp", mime: "image/webp", size: 10 }), "image");
assert.equal(previewKind({ name: "a.svg", mime: "image/svg+xml", size: 10 }), "none");
assert.equal(previewKind({ name: "a.html", mime: "text/html", size: 10 }), "none");
assert.equal(previewKind({ name: "a.md", mime: "text/markdown", size: 10 }), "markdown");
assert.equal(previewKind({ name: "a.csv", mime: "text/csv", size: 10 }), "text");
assert.equal(previewKind({ name: "big.md", mime: "text/markdown", size: 600 * 1024 }), "none");
assert.equal(previewKind({ name: "a.pdf", mime: "application/pdf", size: 10 }), "none");

assert.equal(relativeTime(""), "");
assert.equal(relativeTime("nonsense"), "");
assert.equal(relativeTime(new Date().toISOString()), "just now");
assert.equal(relativeTime(new Date(Date.now() - 5 * 60000).toISOString()), "5m ago");
assert.equal(relativeTime(new Date(Date.now() - 3 * 3600000).toISOString()), "3h ago");
assert.equal(relativeTime(new Date(Date.now() - 2 * 86400000).toISOString()), "2d ago");
console.log("ok test_artifacts");
