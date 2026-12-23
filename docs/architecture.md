# Architecture

Draft by the architect, for a human's agreement. It states how the code is
built today. Where the code does one job in more than one way, the pattern
lists every way. An entry marked **Open** has no decision yet; an entry marked
**Direction** has an issue open to move the code there. `CLAUDE.md` holds the long
per-feature detail; this page is the map.

## Components

| Component | Owns | Where |
|---|---|---|
| Entry point | Boot and wiring only | `run.py` |
| Turn worker | One `agent_worker` per agent: runs a turn, saves the transcript, sends the reply | `src/worker.py` |
| Memory loops | Extraction and dreaming passes, one loop each per container | `src/memory_loops.py` |
| Container | The manifest, the agents, one inbound queue per agent, routing | `src/container.py` |
| Agent | The turn loop, session history, system prompt, cancel | `src/agent/agent.py` |
| Conversation store | Transcripts on disk, titles, resume | `src/agent/conversation_store.py` |
| LLM layer | LiteLLM call, streaming, retry, usage record | `src/llm.py` |
| Channels | One transport each: WebSocket, email, portal client, local web, peer | `src/channels/` |
| Tools | The model's actions and their schemas | `src/tools/` |
| Skills and personas | Markdown the agent loads on demand | `skills/`, `personas/`, `src/skills.py`, `src/persona.py` |
| Memory | Markdown facts, extraction and dreaming passes, indexer | `src/memory_extractor.py`, `src/memory_indexer.py` |
| Scheduler | Cron tasks in `schedules.db`, run as system turns | `src/scheduler.py`, `src/schedule_store/` |
| Domain stores | Portfolio and CRM, each a SQLite file with an engine | `src/portfolio/`, `src/crm/` |
| Usage | Token and cost ledger in `usage.db` | `src/usage_store.py`, `src/usage.py` |
| Local console | Read panels and the browser UI | `src/local_ui/`, `src/channels/local_web.py` |
| Voice | Listener, speaker, providers | `src/voice/` |
| Portal service | Hosted sign-in, billing and browser-to-agent relay. Separate deployable with its own config and database | `portal/` |
| Evals | Task suites and graders | `eval/` |

Each agent owns its private directory (`context_dir`). The container owns the
shared directory (`shared_dir`): profile, workspace, usage db, tokens, email
state. `AgentConfig.for_agent` derives every path (`src/config.py`).

The curator's published corpus (`<shared>/corpus/common-corpus.txt`) is read into each agent's memory block as quoted data. It is the one prompt input checked every turn (by modification time); the rest is read once per session.

## Flows

```
Channel.start() -> IncomingMessage -> in_queue -> route_inbound -> per-agent queue
  -> agent_worker -> Agent.handle() -> call_llm -> tool batch (asyncio.gather) -> loop
  -> OutgoingMessage -> out_queue -> route_outbound -> Channel.send()
```

- Scheduled turns skip the queues: `scheduler._run_task` calls `Agent.handle` directly.
- Memory: transcripts persist to `conversations/`; `periodic_extraction` writes markdown facts; `periodic_dreaming` tidies them.
- Between agents: `ask_agent` (consult, same container) and `handoff` (transfer, sibling or peer container).
- Browser to agent over the hosted path: `portal/ws_browser.py` -> `portal/ws_agent.py` -> `src/channels/portal.py`.

## Patterns

### Background work
One way: a coroutine in the `run.py` TaskGroup, looping on `asyncio.sleep`.
Example: `src/scheduler.py`, `run_scheduler`.
Not: a thread or a subprocess started to loop.

### Blocking work inside a turn
One way: a sync executor in `_SYNC_EXECUTORS`, run by `asyncio.to_thread`.
Example: `src/tools/dispatcher.py`.

### Messages between channels and the core
One way: `IncomingMessage` / `OutgoingMessage` (`src/channels/base.py`) on asyncio queues.
Example: `src/channels/router.py`.
Frames on the wire (WebSocket, portal, local web) are JSON with a `type` field. One way: the outbound reply, audio, reasoning, hello and relay frames are built by `src/channels/frames.py`, and each channel adds its own routing fields (`session_id`, `handoffs`) at the call site. The generated-files frames of the portal are in it too: the browser sends `command: files_request` or `command: file_request` with a `path`, and the container answers with a `files_snapshot` (the rows of `readers.generated_files`) or a `file_data` (base64, any mime type, up to 10 MB, or an `error`), inside an `agent_message` envelope routed by `session_id`. The bytes travel in the frame, so there is no streaming and no link to open in a new tab. The Thinking setting of the portal is two typed frames: `settings_request` reads it and `set_reasoning {level}` changes it; the container answers both with a `settings_snapshot` (`runtime_settings.settings_body`, the same body as the console's `GET /api/settings`, or an `error`) in the same envelope. They are typed so that a container without them drops them as an unknown frame type instead of reading them as an empty chat turn. Not yet in it: the `agent_status`, `meta`, snapshot, upload and document-card frames of the local console. Reasoning text (`reasoning_delta`) is live only: it is never saved, the CLI and email channels drop it, and the portal delivers it ephemerally.

### Storage
Markdown files for memory and identity; SQLite for schedules, usage, portfolio, CRM; JSON for email state; an append-only `generated/.artifacts.jsonl` index of which session made each generated file, read and written only through `src/artifacts.py`; the portal uses its own database (`portal/db.py`, `portal/migrations/`).
One way to open a store: `src/sqlite_util.py`, `connect(path, readonly=, pragmas=)`; each store's `db.py` passes its own pragma (schedules: WAL; CRM and portfolio: foreign keys). One way to add a column to an existing table: `add_missing_columns` in the same file (used by `src/usage_store.py`; the other stores call it when they first need a new column).
One way to write one of the main process's own files atomically: `atomic_write(path, data, mode=, keep_owner_of=)` in `src/atomic_write.py`. It makes a new temp file with `mkstemp` in the file's folder, writes it, renames it over the target, and removes the temp file on any failure (`BaseException`). Never a fixed temp name: an agent owns its folder, and a link planted at a fixed name would make this process write through it (#824, #826). The conversation store, the email state, the curator's published file, the reasoning setting and the memory-item delete use it; a new writer calls it too. The agent's `write` and `edit` tools are another thing (they go through `fs_tools`, truncate in place and use the write allow list).

### The common corpus
One way: `src/curator/` (`Curator` in `store.py`) is the only writer of the instance's shared facts, in a private directory under the container root that every agent's fs tools refuse. Agents read the published file, never the repository. See `docs/curator.md`.

### Configuration
Settings live in three places: `AgentConfig` fields (`src/config.py`), the container manifest (`src/container.py`), and `os.environ`. One way for a channel that has a config dataclass: the dataclass reads its own environment in `from_env`, and `run.py:main` calls it with `os.environ` (`EmailChannelConfig`, `LocalWebConfig` in `src/config.py`). The WebSocket, portal and peer channels have no config dataclass, so `run.py:main` still reads their variables. Secrets are env only. One setting is also changed at run time: the reasoning level (`src/runtime_settings.py`). The order is the level saved in `<context>/settings.json`, then `REASONING_EFFORT`, then `low` (an empty `REASONING_EFFORT` is the model's own default); a saved choice, including a saved off, beats the environment, and boot logs one line when it does.

### One way to read or write a file as an agent
One way: the fs tools (`src/tools/fs_tools.py`) and `attach` go through `_resolve`, which refuses a path inside `AgentConfig.refused_roots` (the private data of sibling agents, filled by `src/container.py`). Do not open a file for a tool with `Path(...)` and skip it. `grep` and `glob` over a parent folder skip refused subtrees. The ripgrep child of `grep` gets the pattern after `-e`, the path after `--`, and `PATH` as its only environment variable (`_rg_env`), so model text is never an option and no key reaches it. In a container with several agents the list also holds the container's credential files (`<shared>/.ws-token`, the email state file, from `secret_roots` in `src/container.py`), the places where a root process keeps secrets (`/proc`, `/run/secrets`, `/root`, `/etc/shadow`, the Docker socket) and every `.env`, `*.env` and `.env.*` file (`AgentConfig.refuse_env_files`). A `.env` that is world-readable stays readable from bash until #757's users are on, so keep it mode 0600 or out of the image. That list is the boundary for reads until a helper process exists. Not covered: `bash` (a separate OS user per agent is a later change); `src/artifacts.py` also calls `_resolve`.

### The environment of a shell command
One way: `_script_env` in `src/tools/bash_tool.py`. A command run by the `bash` tool gets a fixed allowlist of names that hold no secret (`_ENV_ALLOWLIST`: PATH, HOME, locale, CA variables, a few skill settings) and the names in the agent's persona `keys` (`AgentConfig.env_keys`), nothing else. A skill that needs a key means the persona that uses it lists the key by name; `GH_TOKEN` comes only from a persona that declares it. The `webcam` tool (`src/tools/webcam_tool.py`) reads `WEBCAM_DEVICE` and `WEBCAM_RESOLUTION` in the main process, and no shell needs them. The shell never gets `LD_PRELOAD`, `BASH_ENV`, `ENV`, `PYTHONPATH` or `PYTHONSTARTUP`, whatever the parent sets. The portal token, the peer tokens, the pairing token and the keys of other agents are never passed. `document-ingest` is now a tool (`document_ingest`, `src/tools/document_ingest_tool.py`): the model call and the card writes run in the main process, so the shell needs no key for it, and the card is written through the checked open of the write allow list. Mail is sent by the `send_email` tool, ingest by `document_ingest` and the camera by `webcam`, all in the main process, so no persona has to list a provider or mail key for a skill. No shell holds a provider or mail key.

### Errors and logging
One way: module `logging.getLogger(__name__)`, configured once in `run.py:_configure_logging`. A tool never raises to the loop: executors return `"Error: ..."` strings and `Agent._run_tool_call` is the backstop.

### Calls to outside services
LLM: `src/llm.py:call_llm`, with `_is_retryable`. Email: `fastmail.py` with its own send retry in `email.py`. Web: `src/tools/web_fetch.py` calls `httpx` directly, connects to the address it checked (not a second DNS lookup), refuses non-public addresses on every redirect hop, ignores proxy variables, and caps the body at 5 MB and the fetch at 60 s. **Open:** retry is implemented separately for the LLM and for email; that is probably right (different failure modes) but a human should say so.

### Authentication
WebSocket: pairing token in the first frame. Peer: bearer token, `hmac.compare_digest`. Portal client: bearer header. Portal service: sessions and CSRF in `portal/auth.py`, `portal/csrf.py`.
All secret comparisons use `hmac.compare_digest` (`src/channels/ws.py`, `src/channels/peer.py`, `portal/csrf.py`).

### Skills and tools exposed to the model
One way: a skill is markdown in `skills/<name>/SKILL.md`, loaded by `load_skill`. A tool is a schema in `src/tools/schemas.py` plus an executor in `src/tools/dispatcher.py`. A skill's `tools:` field unlocks an opt-in tool.

### Evals
One way to run an eval: `python -m eval run <suite> --model <id>` (`eval/__main__.py`). It boots the server for each model on a free port and a private state directory (`CURUNIR_CONTEXT_ROOT`), runs the suite, and stops the server. The suites are one table, `eval/suites.py`. `python -m eval list` prints it, and `python -m eval models` searches OpenRouter's public model list and saves a choice (`eval/models.py`). The engines behind it are `eval/harness/runner.py` (graded) and `eval/run_evals.py` (capture); `eval/compare_runs.py` compares collected dialogue answers across models.

## Frontend

One chat module, two hosts. The shared files live in `portal/static/chat/` (`chat.js`, `chat.css`, `connection.js`, `sidebar.js`, `uploads.js`): the local console mounts the folder at `/static/chat` today (`src/channels/local_web.py`), and the portal mounts the same folder at `/static/chat` (`portal/app.py`). The portal is built from `portal/` alone, so the one copy sits there. `tests/js/` imports the files from that path.

The local console page (`src/local_ui/static/index.html`) is the host: a sidebar of date-grouped, searchable chats, an agent picker in the header, the chat pane, an Artifacts page, and Settings pages (Schedules, Memory, Usage, plus persona modules). Under 48rem the sidebar is a drawer. The hosted portal's page is the other host (below); it no longer carries its own copy of the chat code (design note: `docs/superpowers/specs/2026-12-03-web-chat-redesign-design.md`).

The Memory page lists a file's `## ` sections as items (`GET /api/memory/items`), each with its source line and a Delete button. Delete hides the row and shows a 6-second Undo bar; the server delete (`DELETE /api/memory/item`) is sent when the bar closes or the page is left. A file with no sections shows as text. Headings and sources use `textContent`; bodies go through DOMPurify.

The chat shows the model's reasoning as one line above the answer: `reasoning_delta` frames (live only, never saved) fill a collapsed-after-the-answer "Thought for N s" line (`renderReasoning` in `portal/static/chat/chat.js`). The text goes in with `textContent`.

A chat can be renamed from the sidebar: the pencil on a row turns its title into a text box (Enter saves, Escape cancels). It sends `{command: "rename", content: <title>, session_id}`, handled in `src/worker.py`; a blank title restores the derived one.

**What a host page supplies.** The console page (`src/local_ui/static/index.html`) is one host; the portal's page is the other, once it moves over. A host gives `createChat` (`portal/static/chat/chat.js`) a mount node, a connection (`connection.js`), `getSessionId()`, a feature set, and hooks: `onSocketOpen`, `onUnhandledFrame`, `onTurnFinal`, `onFollowHandoff`. It gives `createConversationList` (`portal/static/chat/conversations.js`) the list and search nodes, the connection, `getSessionId()`, `setSession(id)`, `newId()`, `rebind()`, and optional `confirmDelete` (without it, delete does nothing), and optional `beforeOpen`, `onRead`, `onBackground`. A host must also offer every inbound frame to `takeAck(msg)` before `chat.handleFrame`: the worker's acknowledgement of a rename is an empty final reply, and left alone it adds an empty bubble to the chat. Anything a host needs that the modules lack becomes a hook, not a fork. The console-only parts (agent picker, Artifacts and Settings pages) stay in its page.

The Thinking setting has one store (`createThinkingStore` in `portal/static/chat/thinking.js`) over `GET`/`PUT /api/settings` on the console and the `settings_request`/`set_reasoning` frames on the portal (`settings_bridge.js` turns each frame pair into a promise; the button stays hidden until the first `settings_snapshot`, so a container without the frames shows none). The chat's "Thinking" button (an option of `createChat`: `thinking: {store, agentLabel, onOpenSettings}`) and the console's Settings page both read and write it, so there is one setting per agent. A model that ignores thinking disables both, says so, and keeps the choice. When thinking is on and a turn ends with no reasoning frames, the reply says "This model did not share its thinking."

The portal serves one chat page at `/` (`portal/static/index.html`), built on the shared modules, for desktops and phones alike; `/m` and `/next` redirect to it (phones used to be sent to a separate `mobile.html`, and the page was built at `/next`). It turns on `resyncOnOnline` (the browser can connect before the agent does: if the server reports the agent not online after a bootstrap, history, skills and the conversation list are requested again when it comes online; a page that loads with the agent already online asks once). Page shell styles (layout, header, sidebar, phone drawer) live in `portal/static/chat/shell.css`, and the drawer's script in `shell.js`, shared by both hosts. The Scratchpad is a second `createChat` instance (session id `scratch`) in a dialog on the same socket; the host routes frames with that session id to it, and closing the dialog sends `scratch_discard` and clears the pane. Artifacts are on the page too: the Artifacts list and preview are the shared `portal/static/chat/artifacts.js` (and `artifacts.css`), which each host feeds from its own source. The console reads `GET /api/files` and `/api/files/download`; the portal sends `files_request` and `file_request {path}` over the socket and gets `files_snapshot` and `file_data` frames back (up to 10 MB), so a download there is the bytes saved from the page.

Voice is the portal's own screen (`portal/static/voice.html`, `/m/voice`: the phone is the microphone and speaker, and it needs the audio worklets in `portal/static/voice/`). The chat reaches it through the optional `voiceEntry: {href}` option of `createChat`, which adds a Voice button next to the message box; the portal's chat page at `/` turns it on. The button's address names the open conversation (`/m/voice?session=<id>`), so the spoken exchange continues that chat; the voice screen accepts only an id of letters, digits and hyphens (never `scratch`), stores it under the chat page's session key, and its "Aa" button goes back to `/`, which opens the same conversation with the exchange in it. Voice conversations are saved like text ones and appear in the sidebar.

**The fold (#699).** A reply with tool steps shows one line above the answer: "Working, 2 steps" while it runs, "Worked for 40 s · 2 steps" after (`portal/static/chat/work.js`, wired in `chat.js`). It opens to show the thinking, the text written before each step, and the steps, in order. The answer is the last stretch of text. Text streams at full weight until the next tool step starts, then folds. If a turn ends on a step with nothing after it, the last stretch comes back out as the answer; a stop (the server's `(interrupted)` marker) says "Stopped." A reloaded chat folds the same way from the same segment numbers, without times (none are kept). A turn with no step keeps the "Thought for N s" line for thinking alone. Decision #589 had shown all the text at one weight; @jac chose to fold it.

**The WebSocket channel (`src/channels/ws.py`, port 8765) has no bundled client any more.** The terminal client `cli.py` was removed (the web console and the portal are the interfaces). The channel stays, with its pairing token and origin rules, because the evals drive the agent over it (`python -m eval`, `eval/harness/runner.py`) and other programs may.

