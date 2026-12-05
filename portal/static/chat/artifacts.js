// artifacts.js — the Artifacts page's logic, shared by every host: a searchable list of the
// files the agent made (newest first, grouped by day), and a preview panel.
//
// createArtifacts({listEl, filterEl, previewEl, refreshBtn, source}) draws into the host's nodes.
// The host supplies `source`, which knows how to reach the files:
//   source.list()          -> Promise<rows>   rows are {relpath, name, size, mtime (seconds), mime}
//   source.fetchBlob(row)  -> Promise<Blob>   the file's bytes
//   source.downloadHref(row)  optional: a URL that downloads the file (the console streams it);
//                             without it, Download fetches the bytes and saves them.
//
// Preview: Markdown renders in a sandboxed frame (no scripts, no same-origin access, a CSP that
// blocks outside loads) after DOMPurify; other text is plain text; png, jpeg, gif and webp show
// from a blob; everything else (including .html and .svg) shows its name and size and offers
// Download only. File names and error text go in with textContent.

import { convGroup } from "./conversations.js";

// "just now", "5m ago", "3h ago", "2d ago", then the date.
export function relativeTime(iso) {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  if (isNaN(then)) return "";
  const s = Math.max(0, (Date.now() - then) / 1000);
  if (s < 60) return "just now";
  const m = Math.floor(s / 60);
  if (m < 60) return m + "m ago";
  const h = Math.floor(m / 60);
  if (h < 24) return h + "h ago";
  const d = Math.floor(h / 24);
  if (d < 7) return d + "d ago";
  return new Date(iso).toLocaleDateString();
}

export function fmtBytes(n) {
  n = n || 0;
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  return (n / (1024 * 1024)).toFixed(1) + " MB";
}

export function fileBadge(name, mime) {
  const ext = (name.split(".").pop() || "").toLowerCase();
  return (ext && ext !== name.toLowerCase() ? ext : (mime || "file").split("/").pop()).slice(0, 4).toUpperCase();
}

const TEXT_EXT = /\.(md|txt|csv|json|ya?ml|log|xml|toml|ini)$/i;
const IMAGE_MIME = /^image\/(png|jpeg|gif|webp)$/;

// A preview kind for a row: "image", "markdown", "text" or "none".
export function previewKind(row) {
  if (IMAGE_MIME.test(row.mime || "")) return "image";
  if (TEXT_EXT.test(row.name) && row.size <= 512 * 1024) return /\.md$/i.test(row.name) ? "markdown" : "text";
  return "none";
}

export function createArtifacts({ listEl, filterEl, previewEl, refreshBtn, source }) {
  let rows = [];
  let previewUrl = null;   // blob URL of the image being previewed, revoked when replaced or closed
  const dropPreviewUrl = () => { if (previewUrl) { URL.revokeObjectURL(previewUrl); previewUrl = null; } };

  async function load() {
    listEl.innerHTML = '<div class="files-empty">Loading…</div>';
    try {
      rows = await source.list();
      render();
    } catch (e) {
      listEl.innerHTML = "";
      const err = document.createElement("div");
      err.className = "files-empty";
      err.setAttribute("role", "alert");
      err.textContent = "Could not load files: " + e.message;
      listEl.appendChild(err);
    }
  }

  function render() {
    const q = (filterEl.value || "").trim().toLowerCase();
    const shown = q ? rows.filter((f) => f.name.toLowerCase().includes(q) || f.relpath.toLowerCase().includes(q)) : rows;
    listEl.innerHTML = "";
    if (!shown.length) {
      listEl.innerHTML = rows.length
        ? '<div class="files-empty">No files match.</div>'
        : '<div class="files-empty"><b>No files yet.</b><br>Files Curunir makes for you appear here. Ask for a PDF or a note.</div>';
      return;
    }
    let lastDay = null;
    for (const f of shown) {
      const day = convGroup(new Date(f.mtime * 1000).toISOString());
      if (day !== lastDay) {
        lastDay = day;
        const h = document.createElement("div");
        h.className = "files-day";
        h.textContent = day;
        listEl.appendChild(h);
      }
      const row = document.createElement("button");
      row.type = "button";
      row.className = "files-row";
      row.title = f.relpath;
      row.innerHTML = '<span class="files-badge" aria-hidden="true"></span><span class="files-name"></span><span class="files-meta"></span>';
      row.querySelector(".files-badge").textContent = fileBadge(f.name, f.mime);
      row.querySelector(".files-name").textContent = f.name;
      row.querySelector(".files-meta").textContent = fmtBytes(f.size) + " · " + relativeTime(new Date(f.mtime * 1000).toISOString());
      row.addEventListener("click", () => {
        listEl.querySelectorAll(".files-row.sel").forEach((x) => x.classList.remove("sel"));
        row.classList.add("sel");
        openPreview(f);
      });
      listEl.appendChild(row);
    }
  }

  async function save(f, btn) {
    const old = btn.textContent;
    btn.textContent = "Downloading…";
    try {
      const url = URL.createObjectURL(await source.fetchBlob(f));
      const a = document.createElement("a");
      a.href = url; a.download = f.name;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      btn.textContent = old;
    } catch (e) {
      btn.textContent = "Download failed: " + e.message;
      setTimeout(() => { btn.textContent = old; }, 3000);
    }
  }

  async function openPreview(f) {
    dropPreviewUrl();
    previewEl.hidden = false;
    previewEl.innerHTML = '<div class="art-ph"><b></b><span class="art-dl"></span><button type="button" class="art-close" aria-label="Close preview">✕</button></div><div class="art-pb">Loading…</div>';
    previewEl.querySelector("b").textContent = f.name;
    const slot = previewEl.querySelector(".art-dl");
    const href = source.downloadHref ? source.downloadHref(f) : null;
    if (href) {
      const a = document.createElement("a");
      a.textContent = "Download"; a.href = href; a.setAttribute("download", "");
      a.setAttribute("aria-label", "Download " + f.name);
      slot.replaceWith(a);
    } else {
      const btn = document.createElement("button");
      btn.type = "button"; btn.textContent = "Download";
      btn.setAttribute("aria-label", "Download " + f.name);
      btn.addEventListener("click", () => save(f, btn));
      slot.replaceWith(btn);
    }
    previewEl.querySelector(".art-close").addEventListener("click", () => { previewEl.hidden = true; dropPreviewUrl(); });
    const body = previewEl.querySelector(".art-pb");
    try {
      const kind = previewKind(f);
      if (kind === "image") {
        const blob = await source.fetchBlob(f);
        const img = document.createElement("img");
        img.alt = f.name;
        dropPreviewUrl();
        previewUrl = URL.createObjectURL(blob);
        img.src = previewUrl;
        body.replaceChildren(img);
      } else if (kind === "markdown" || kind === "text") {
        const text = await (await source.fetchBlob(f)).text();
        if (kind === "markdown" && window.marked && window.DOMPurify) {
          const fr = document.createElement("iframe");
          fr.setAttribute("sandbox", "");
          fr.title = f.name;
          fr.style.cssText = "width:100%;height:100%;border:0;background:#fff";
          fr.srcdoc = '<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:"><base target="_blank"><body style="font:15px/1.5 system-ui;color:#1a1a1f;padding:8px">' + window.DOMPurify.sanitize(window.marked.parse(text));
          body.replaceChildren(fr);
        } else {
          const pre = document.createElement("pre");
          pre.textContent = text;
          body.replaceChildren(pre);
        }
      } else {
        body.textContent = fmtBytes(f.size) + " · " + (f.mime || "unknown type") + ". No preview for this type; use Download.";
      }
    } catch (e) {
      body.textContent = "Could not load this file: " + e.message;
      body.setAttribute("role", "alert");
    }
  }

  if (refreshBtn) refreshBtn.addEventListener("click", load);
  filterEl.addEventListener("input", render);
  // Opening the page afresh: close any preview left from the last visit (on a phone it covers the list).
  function reset() {
    previewEl.hidden = true;
    dropPreviewUrl();
    listEl.querySelectorAll(".files-row.sel").forEach((x) => x.classList.remove("sel"));
  }
  return { load, render, reset };
}
