# Web chat redesign: design note

Board thread: http://minipc-1.taild87368.ts.net:8080/t/22371

## Problem

The web chat has two copies. The local console serves `src/local_ui/static/chat.js` and its siblings. The hosted portal carries a pasted copy of the chat code inside `portal/static/index.html`, with a comment pointing at `chat.js` and nothing that checks the two agree. A redesign would have to be made twice.

The portal is built from the `portal/` folder alone (`rootDir: portal` on Render, and `portal/Dockerfile` copies only that folder). It cannot read `src/`. The agent image copies the whole repo, so it can read `portal/static/`.

## Decision

The shared chat files live in `portal/static/chat/`: `chat.js`, `chat.css`, `connection.js`, `sidebar.js`, `uploads.js`. The local console serves them today: it adds one mount in `src/channels/local_web.py` that serves the folder at `/static/chat`. The portal does not serve the folder yet; it will when the second pull request replaces its pasted copy and adds a mount in `portal/app.py`. There is one copy and no copy step. The node tests in `tests/js/` import from the new path.

Fallback, if `src/` should not read a path under `portal/`: keep the canonical files in `src/local_ui/static/` and commit a copy under `portal/static/chat/`, made by a script and checked by a test that fails when the two differ.

## What happens to the old copy in `portal/static/index.html`

Part one leaves it in place. It has portal-only concerns (sign-in state, the scratchpad second instance, the voice entry) that are not yet behind hooks. Part one moves the local console to the shared module and the new layout. A second pull request replaces the pasted copy with the shared module and deletes it. Until then the comment in the portal page names the shared files as canonical.

## Out of scope

- The wire format and the fixed session ids (`portal`, `local`, `scratch`) and `agent` routing.
- The local console's access rules: pairing token, origin allowlist, loopback bind. The new mount serves static files only.
- `cli.py` and the WebSocket channel (a later pull request). `webui.html` is removed in this one: nothing refers to it.
- Voice mode (part two). Vendoring `marked` and `highlight.js` (a separate decision).
- Backend fields the design reads when they exist: #661 to #665.

## Interface

Option B from the board thread: a sidebar with date-grouped history, an agent picker in the header, a rounded composer, file cards in replies with a preview panel and an Artifacts library, a Settings page holding Skills, Schedules, Memory and Usage. Sizes in rem. Muted text on panels uses `#5f6672` in the light theme, which is 5.27:1 on `#f4f4f8`.
