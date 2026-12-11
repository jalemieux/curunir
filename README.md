# Curunir — *the man of skill*

A configurable agent framework for building specialized digital assistants. Define an identity, add skills, connect channels — get a capable assistant tailored to your domain.

## Philosophy

Curunir is built on lessons learned from building multiple agentic loop-based assistants using various frontier models:

- **Models are best with bash.** Modern frontier models find the most agency when given shell access and file tools.
- **Skills are prompts.** Complex workflows are captured as markdown instructions the agent loads on demand. Markdown instructions that reference the base tools and any CLI tools available in the container.
- **Context rot is real.** Drift and noise degrade model performance. The system prompt stays minimal — identity, skill manifest, timestamp — and skills are loaded only when needed.
- **Memory is markdown.** Frontier models are very good at reading multi-layered structured markdown files. In our experimentation, this produced better results than sophisticated vector-based RAG pipelines.
- **Conversational onboarding** — first-run setup runs inside the agent (6 prompts: profile, preferences, personality). Slash commands `/onboarding`, `/profile`, `/preferences`, `/personality` are available afterwards to refresh any section.

## Architecture

```
   Channels                                     Core              LLM
   ───────────────────                      ──────────────    ────────────

   WebSocket          ┐     ┌──────────┐    ┌────────────┐    ┌──────────┐
   Email (IMAP/SMTP)  ┼────►│ in_queue │───►│            │◄──►│ LiteLLM  │
   Portal (hosted)    ┤     └──────────┘    │ Agent loop │    └──────────┘
   Local web console  ┘                     │  max 200   │
                                            │ iterations │    ┌────────────────┐
   WebSocket         ◄┐    ┌───────────┐    │            │◄──►│   tool batch   │
   Email (IMAP/SMTP) ◄┤    │ out_queue │    │            │    │ asyncio.gather │
   Portal (hosted)   ◄┼────┤ + router  │◄───│            │    └────────────────┘
   Local web console ◄┘    └───────────┘    └────────────┘

     Tools   glob  grep  read  edit  write  bash  load_skill  web_fetch
             delegate  schedule  attach
     opt-in  portfolio  crm  to_audio      ← unlocked by a skill's `tools:`
```

```
   Background workers (run.py TaskGroup)      Persistent state (context/)
   ─────────────────────────────────────      ───────────────────────────
   channel listeners                          conversations/       transcripts
   agent_worker                               memory/              markdown facts
   route_outbound                             workspace/           deliverables + scratch
   scheduler            cron → agent turn     schedules.db         cron tasks
   periodic_extraction  transcripts → memory  memory/portfolio.db  balance sheet
   periodic_dreaming    memory housekeeping   memory/crm.db        leads / pipeline
                                              usage.db             token/cost ledger
```

Messages arrive from any channel, enter the in-queue, and are processed by
the agent loop. The agent calls an LLM (via LiteLLM) with conversation
history and tool schemas, streams text deltas back to the channel, and
iterates up to 200 tool-calling rounds per turn. Each round dispatches its
whole tool batch concurrently through `asyncio.gather()`. Replies leave via
the out-queue and are routed back to the originating channel.

Three background loops run alongside the channels. The **scheduler**
evaluates cron tasks in the SQLite store `context/schedules.db` every ~60s
and submits due ones as system-initiated turns. **Extraction** is
disk-driven rather than session-driven: transcripts persist to
`context/conversations/`, and a periodic pass summarizes every conversation
that has settled (idle ~5 min) and grown since its last extraction, writing
durable facts into `context/memory/` and an archive summary under
`context/memory/archives/`. `/clear` forces the same extraction inline
before deleting the transcript. A nightly **dreaming** pass runs the
`dreaming` skill to keep the memory tree tidy. Per-call token usage and cost
land in a local SQLite ledger at `context/usage.db`.

The Stop button while the agent is working triggers a cooperative cancel: the
in-flight LLM call and current tool run to completion, any remaining tools
in the batch are stubbed with `(interrupted)`, and the turn returns cleanly.
Channels deliver the cancel out-of-band (the agent queue is blocked inside
`handle()`).

When the main model is text-only, image attachments are routed through
`VISION_MODEL` — a vision-capable sidecar that describes each image as text
— before reaching the main model. Boot fails fast if `MODEL` lacks vision
support and no `VISION_MODEL` is configured.

## Project Structure

```
curunir/
├── run.py                  # Entry point — wires channels, queues, agent, workers
├── src/
│   ├── agent/              # Agent loop, system prompt builder, conversation store
│   ├── channels/           # WebSocket, Email, Portal, Local Web UI channels and router
│   ├── local_ui/           # Loopback web console: read adapters + static SPA
│   ├── tools/              # Tool schemas, dispatch, and executors
│   ├── portfolio/          # SQLite balance-sheet engine (db.py + engine.py)
│   ├── crm/                # SQLite lead/pipeline engine (db.py + engine.py)
│   ├── schedule_store/     # SQLite schedule store (db.py + engine.py)
│   ├── config.py           # AgentConfig dataclass
│   ├── llm.py              # LLM interface (LiteLLM) with transient/mid-stream retry
│   ├── persona.py          # Persona bundle loader (allowlist + prompt layers)
│   ├── modules.py          # Module → gating skill → UI panel/endpoint mapping
│   ├── skills.py           # Skill manifest and loader
│   ├── slash_commands.py   # Slash dispatcher (intercepted + skill-forcing)
│   ├── document_ingest.py  # One-shot document-card ingestion
│   ├── memory_extractor.py # Conversation → durable memory facts
│   ├── memory_indexer.py   # Timeline + per-topic memory indexes
│   ├── scheduler.py        # Cron task runner (reads context/schedules.db)
│   ├── usage_store.py      # SQLite per-call token/cost ledger
│   └── usage.py            # `python -m src.usage` reporting CLI
├── skills/                 # Drop-in skills (each a dir with SKILL.md)
├── personas/               # Deployment bundles (default, finance, marketing, companion)
├── portal/                 # Standalone FastAPI portal app (separate project)
├── eval/                   # Capture-only suites + graded harness and persona suites
├── onboarding/             # First-run identity scaffolding
├── tests/                  # Async pytest suite
├── docs/                   # Deployment, local-LLM, document-ingestion, design notes
├── context/                # Gitignored runtime volume (mounted/configured)
│   ├── identity.md         # Assistant persona and instructions
│   ├── memory/             # Persistent markdown memory store (+ portfolio.db, crm.db)
│   ├── conversations/      # Per-session transcripts (source of truth)
│   ├── input/              # Drop-zone for user-supplied input files
│   ├── workspace/          # Everything the agent produces
│   │   ├── generated/      # Deliverables (research reports, memos, exported PDFs)
│   │   └── scratch/        # Transient/intermediate files (safe to delete)
│   ├── schedules.db        # SQLite cron-task store evaluated by scheduler
│   └── usage.db            # SQLite per-call token/cost ledger
├── workspace/              # Gitignored host volume for the rotating log (LOG_FILE)
└── Dockerfile              # Container with Python 3.12, ripgrep, pandoc, LaTeX, git
```

`context/` is the single gitignored runtime volume, and the split inside it
tracks file provenance: `identity.md`, `memory/`, `input/`, and the SQLite
stores hold everything supplied **to** the agent, while `context/workspace/`
holds everything it **produces** — deliverables under `generated/` (what the
local console's Files rail lists and what `attach` sends) and throwaway
working files under `scratch/`. Skills writing files to disk follow this
convention; see `src/tools/README.md` for the full output-path rules. The
separate top-level `workspace/` is only a bind-mount target for the rotating
log (`LOG_FILE`), not an agent output path.

The same tree also splits by **owner**. `identity.md`, `memory/`,
`conversations/`, `schedules.db` and `skills/` are the agent's *private*
context (`AgentConfig.context_dir`); `workspace/`, `uploads/`, `usage.db`,
`.ws-token` and `email_state.json` are the *shared* area of the container
(`AgentConfig.shared_dir`). With one agent, as today, both are `context/`
and nothing moves. The split exists so a container can later host several
agents, each with its own private context under `context/agents/<name>/`
and one shared area — see
`docs/superpowers/specs/2026-09-26-agents-and-containers-design.md`.

## Try it out

The fastest way to see what curunir is like is to run one agent on your own
machine and talk to it in a browser. You need Docker and an API key for one
LLM provider. The default model is Anthropic's Claude Sonnet; any provider
LiteLLM supports works by setting `MODEL` (see `.env.example`).

1. **Clone and configure.** Two lines of `.env` are enough to start: the API
   key for your model's provider, and the switch for the web console.

   ```bash
   git clone https://github.com/jalemieux/curunir.git
   cd curunir
   cat > .env <<'EOF'
   <PROVIDER>_API_KEY=...
   LOCAL_UI_ENABLED=true
   EOF
   ```

   Replace `<PROVIDER>` with your provider's name in upper case. That is the
   variable LiteLLM reads for the provider prefix of `MODEL`: with no `MODEL`
   set the default is an `anthropic/...` model, so the key is Anthropic's;
   add a line such as `MODEL=openrouter/<model>` and it is
   `OPENROUTER_API_KEY` instead.

2. **Build and start.** The first build takes several minutes because the
   image ships pandoc, TeX and Chromium for the report and browser skills;
   later starts are seconds.

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build curunir
   ```

3. **Open the console.** The boot log prints a line like
   `Local web console enabled on http://0.0.0.0:8766/?token=...`; open
   that URL with `localhost` in place of `0.0.0.0`. The token is also in
   `context/.ws-token`, so on a Mac this is a shortcut:

   ```bash
   open "http://localhost:8766/?token=$(cat context/.ws-token)"
   ```

   The WebSocket channel on port 8765 is for programs (the evals use it); the browser console above is the interface.

4. **Say hello.** There is no identity yet, so your first message starts a
   six-prompt onboarding (who you are, how you like to work, the agent's
   personality). It writes `context/identity.md`, and from then on the
   agent is yours. Try `/help` for the slash commands, `/skills` for the
   catalog, or just ask it to do something: research a topic, schedule a
   daily digest, read a file you drop in `context/workspace/`.

Everything the agent learns lives in `context/` (identity, memory,
schedules, conversations). Stop it with Ctrl-C; start it again and it
remembers. Delete `context/` to start over from onboarding.

**Without Docker.** Python 3.12+ runs the same thing without the PDF and
browser toolchain:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python run.py              # WebSocket on :8765, console on :8766
```

**Running it for real.** Once you want an agent that stays up, has an
email address, or hosts several agents, move to a host that pulls the
prebuilt image instead of building from source. The image on GHCR is
private today, so that path needs a GitHub token with `read:packages`;
see **[docs/deployment.md](docs/deployment.md)** and
[Containers](#containers-several-agents-in-one-process).

## Quick Start

### Local

```bash
git clone https://github.com/jalemieux/curunir.git
cd curunir
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # add your API key
python run.py               # starts the server (the console on :8766, the WebSocket channel on :8765)
```

On a fresh checkout `context/identity.md` doesn't exist yet, so the agent
auto-runs the `onboarding` skill on your first message — six prompts across
profile, preferences, and personality, the last of which writes
`context/identity.md`. Re-run any section later with `/profile`,
`/preferences`, `/personality`, or the whole thing with `/onboarding`. To
skip the conversation, pre-seed `context.default/identity.md` from
`onboarding/questions.md` instead — see
**[onboarding/README.md](onboarding/README.md)**.

### Docker (local dev)

```bash
# Agent only
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build curunir

# Full stack (agent + portal + postgres)
docker compose --profile portal \
  -f docker-compose.yml -f docker-compose.dev.yml up --build
```

The portal and postgres services sit behind a `portal` compose profile, so
`--profile portal` is required whenever you want the hosted browser UI. The
dev override re-adds `build:` for both services so you iterate locally
instead of pulling from GHCR, bind-mounts `./portal` into the portal
container, and enables uvicorn `--reload`.

### Deployment

Production hosts pull a versioned image from GHCR
(`ghcr.io/jalemieux/curunir`) — they do not run a source checkout. The
portal deploys independently to render.com from its own GHCR image
(`ghcr.io/jalemieux/curunir-portal`). See **[docs/deployment.md](docs/deployment.md)**
for the host layout, the GHCR login flow, and `scripts/deploy.sh`.

### Local LLM backend

To run against a local model server (llama.cpp, Ollama, vLLM, LM Studio)
instead of a hosted API — including Apple Silicon GPU offload, context/swap
tuning, capping reasoning tokens, and the Docker `host.docker.internal`
wiring — see **[docs/local-llm.md](docs/local-llm.md)**.

### Chat controls

| Input | Effect |
|---|---|
| `/help` | Show available commands and skills |
| `/skills` | List registered skills |
| `/clear`, `/new`, `/reset` | Reset the session (and trigger memory extraction) |
| `/<skill-name> [args]` | Force the agent to use a specific skill (e.g. `/identity update my voice`) |
| The agent picker in the console header | Talk to one agent of a multi-agent container (see Containers) |
| The attach button, drag and drop, or paste | Add a file to the next message |
| **The Stop button while the agent is working** | Send an interrupt — the agent finishes the in-flight tool, skips any remaining tools in the batch, and replies `(interrupted)` |

Slash commands have two layers: an explicit registry for utility ops
(`/help`, `/skills`, `/clear`), and a fallback that turns any
`/<skill-name>` into a skill-forcing prompt for the agent. They work
identically over the WebSocket channel, the portal, and the local web console.
Channels forward slash text to `agent_worker` as `command="slash"` messages
— dispatch happens there so channels stay ignorant of the skill registry.
The persona allowlist is enforced at dispatch too, so `/<skill>` outside the
active persona's allowlist is rejected. Cancellation is the only
slash-adjacent action handled channel-side, as an out-of-band
`{"command": "interrupt"}` frame (bound to the Stop button), because the
agent worker is blocked during a turn and can't drain the queue in time.

#### Email Channel (Fastmail — IMAP/SMTP)

The email channel uses [Fastmail](https://fastmail.com) over IMAP (inbound) and SMTP (outbound) on a custom domain (e.g. `curunir.ai`). Create the mailbox and an **app-specific password** in Fastmail settings, then set:

```bash
EMAIL_ENABLED=true
FASTMAIL_USER=jac@curunir.ai
FASTMAIL_PASSWORD=your_fastmail_app_password
FASTMAIL_INBOX=jac@curunir.ai          # the From address; defaults to FASTMAIL_USER
EMAIL_ALLOWED_SENDERS=alice@example.com,bob@example.com
```

Outbound mail goes only to those addresses while `EMAIL_RESTRICT_OUTBOUND` is `true` (the default). With no `EMAIL_ALLOWED_SENDERS`, no mail is sent at all until you set it or set `EMAIL_RESTRICT_OUTBOUND=false`.

The channel polls the INBOX every `EMAIL_POLL_INTERVAL` seconds (default 60) via IMAP, and sends replies via SMTP — text-only when there are no attachments, or a `multipart/mixed` message with explicit `In-Reply-To`/`References` threading headers when attachments are included. Spam is filtered server-side into Fastmail's Junk folder (which the channel never polls), so INBOX is pre-filtered. The discovery cursor (keyed on the RFC822 `Message-ID` and `Date`) is persisted to `./context/email_state.json` so restarts resume without reprocessing history. Replies carry a stable generated `Message-ID` reused across retries so a duplicate delivery (after a lost SMTP ack) is dedupable by the receiving server.

Delivery is decoupled from discovery so an outbound failure can't silently drop a message. Every inbound is recorded in a durable **pending-reply ledger** in the same state file the moment it is queued, and only cleared once its reply is confirmed sent. If a reply send fails (DNS/network/SMTP error), the computed reply is stored and re-sent with exponential backoff (`EMAIL_SEND_RETRY_BACKOFF`, default 30s) up to `EMAIL_SEND_MAX_RETRIES` (default 5) attempts before being dead-lettered and escalated at ERROR; `EMAIL_FAILURE_ALERT_THRESHOLD` (default 5) consecutive failures also escalates. On restart the ledger is re-driven (unanswered inbound re-enqueued, failed sends re-sent). A genuine first run skips pre-existing mail, but a *corrupt* state file is never fast-forwarded — the channel alerts and waits for an operator to repair or remove it.

See `.env.example` for the full list of email-related variables.

#### Portal Channel (hosted web UI)

The portal is a standalone FastAPI app (in `portal/`) that gives the agent a multi-user browser front end with email-link sign-in, per-tab sessions, and drag-drop attachments. The curunir container dials *out* to the portal over WebSocket on startup; the portal multiplexes each browser to the matching container.

Enable it by setting:

```bash
CURUNIR_PORTAL_URL=wss://your-portal.example.com/ws/agent
CURUNIR_PORTAL_TOKEN=<bearer-token-issued-by-portal>
```

Every finalized agent response in the portal carries a Copy / Print action row. Copy writes the response markdown to the clipboard; Print opens the browser's print dialog on a clean, paper-styled copy of that response, which can then be saved as a PDF.

See **[portal/README.md](portal/README.md)** for portal deployment and the local `docker compose --profile portal up` dev path.

#### Local Web UI (operator console served from the container)

A lightweight, operator-only web console served directly from the curunir
container — the co-located counterpart to the hosted portal. Where the
portal relays chat through a remote service, this UI reads the
container-local stores *directly*, through thin adapters
(`src/local_ui/readers.py`) over the same read APIs the CLIs use, so the
panels can't drift from `python -m src.usage` / `portfolio.py` / `crm.py`.

| Tab | What it shows |
|---|---|
| **Chat** | Full chat parity with the portal — same wire protocol, theme toggle, live tool ticker, attachments, skills picker — bridged straight into the local agent queues. A left sidebar lists conversations (title · channel badge · relative time) for resume/new/delete; a right rail lists `context/workspace/generated/` for one-click download. |
| **Usage** | Token dashboard over `context/usage.db`: in/out/cached cards, a daily stacked-bar trend (inline HTML bars — no chart CDN, works offline), and a breakdown toggled across conversation-or-job / model / day. Scheduled-job runs collapse `sched:<id>:<ts>` → `sched:<id>`. |
| **Schedules** | Collapsible card per cron task — scannable header (id · humanized cron · state · next fire), Markdown-rendered prompt on expand. The one **write** surface: create / edit / enable-disable / delete through token-gated REST routes that delegate to the same `schedule_store.engine` the `schedule` tool uses. |
| **Memory** | Sandboxed walk of the `context/memory/` tree, rendered as Markdown. |
| **Balance Sheet** | *(finance persona)* Net-worth hero with a values-as-of staleness caveat, an allocation bar, holdings grouped by class into collapsible sections with per-class subtotals, and year-to-date trades + realized P&L. |
| **CRM** | *(marketing persona)* Pipeline-by-stage cards, leads grouped by stage, and a recent-activity interaction ledger. |

Balance Sheet and CRM are persona-gated **modules** (`src/modules.py`): a
module renders only when the persona's allowlist names its gating skill
(`balance-sheet`, `crm`), and its endpoints 404 otherwise — after the token
check, so an unauthenticated probe still gets 401 and can't enumerate them.
Apart from schedule editing, the console is read-only; all other writes stay
with the existing tools and skills.

Off by default. Enable it with:

```bash
LOCAL_UI_ENABLED=true
# LOCAL_UI_HOST=127.0.0.1   # 0.0.0.0 inside Docker (compose sets this)
# LOCAL_UI_PORT=8766
```

It binds loopback and reuses the WS channel's `context/.ws-token` pairing
token and Origin allowlist — no separate auth. Open it at
`http://localhost:8766/?token=<token>` (the token is printed in the startup
log and stored in `context/.ws-token`).

## Attachments

Channels accept file uploads (portal drag-drop / file picker, email MIME parts, WebSocket frames) and stage them as a manifest on the inbound message. `run.py:build_multimodal_content` then converts that manifest into LiteLLM content blocks before the agent sees the message.

Supported formats:

| Format | Handling | Size cap (portal) |
|---|---|---|
| Images — PNG, JPEG, GIF, WEBP | Inlined as base64 `image_url` blocks (vision models) | 5 MB |
| PDF | Text extracted via `pypdf`, fenced text block tagged with filename + page count | 10 MB |
| DOCX | Text extracted via `python-docx`, fenced text block | 10 MB |
| Plain text — `.md`, `.txt`, `.csv`, `.json`, `.yaml`, `.log`, `.xml`, `.toml`, `.ini`, etc. | Decoded as UTF-8, fenced text block | 256 KB |

Total upload size per message is capped at 20 MB. Unsupported formats are filtered out by the portal file picker (`accept=` allowlist) and rejected client-side; if a binary somehow reaches the backend, it falls back to a notice block describing the file rather than crashing.

**Large documents get a card, not a dump.** A one-shot, tool-free LLM call
(`src/document_ingest.py`) turns a document into a ~1k-token **document
card** — a navigation map with line references — written next to the staged
file as `<file>.card.md`. The conversation carries the card; the raw text is
consulted through targeted `read` calls the card points at. The local web
console ingests eagerly on upload for files over `DOC_CARD_MIN_BYTES`
(default 50 KB), and the `read` tool enforces the same discipline
everywhere: a no-`limit` read of a file over `READ_GATE_BYTES` returns the
card (or a numbered head preview) rather than the whole body. See
**[docs/document-ingestion.md](docs/document-ingestion.md)**.

To add a new inline format: branch in `build_multimodal_content` (`run.py`), add the parser to `requirements.txt`, extend the portal's `accept=` allowlist and `stageFile` validator (`portal/static/index.html`), and cover both with tests in `tests/test_build_content.py` (mock the parser to keep tests hermetic).

## Adding Skills

Drop a directory into `skills/` with a `SKILL.md` file:

```
skills/
└── my-skill/
    └── SKILL.md
```

The `SKILL.md` uses YAML frontmatter for discovery:

```yaml
---
name: my-skill
description: When to use this skill
---

# My Skill

Instructions the agent follows when it loads this skill...
```

Skills appear in the agent's system prompt as a manifest table. The agent calls `load_skill` to fetch full instructions on demand.

### Paths inside a skill

Never write `context/...` literally in a `SKILL.md`. Use two placeholders,
which are substituted when the skill is loaded:

| Placeholder | Renders to | Use for |
|---|---|---|
| `{{context}}` | the agent's private context dir | `memory/`, `identity.md`, `conversations/`, `schedules.db`, `skills/` |
| `{{shared}}` | the container's shared area | `workspace/generated/`, `workspace/scratch/`, `uploads/` |

```markdown
Append the ledger entry to `{{context}}/memory/digest-sent.md` and write the
report to `{{shared}}/workspace/generated/digest-{date}.md`.
```

With a single agent both render to `context`, so the instructions read
exactly as before. A test (`tests/test_path_placeholders.py`) fails the
build if a raw `context/memory`, `context/workspace` or similar creeps back
into `skills/` or the persona prompts. Two exceptions: keep the frontmatter
`description` and `portal_summary` as prose (they are shown unrendered in
`/help` and the portal), and reference files the agent opens with `read`
are not rendered, so describe paths in words there.

Scripts shipped with a skill get the same values from the environment. The
`bash` tool exports `CURUNIR_CONTEXT_DIR` and `CURUNIR_SHARED_DIR` (absolute
paths) into every command it runs; a script defaults its store paths from
them and falls back to `context/` when run by hand:

```python
DEFAULT_DB = os.path.join(os.environ.get("CURUNIR_CONTEXT_DIR") or "context",
                          "memory", "my-skill.db")
```

### Skill Visibility

Three optional frontmatter flags control where a skill shows up:

```yaml
---
name: my-skill
description: When to use this skill
hidden: true             # Omit from the system-prompt manifest
portal_summary: "..."    # List in the portal Skills panel (user-facing one-liner)
portal_starter: true     # Also surface as an empty-page starter (requires portal_summary)
---
```

- `hidden: true` keeps the skill in the registry — still loadable via `load_skill` and `/skill-name` — but drops it from the agent's manifest, so the agent won't route to it on its own. Use it to trial a skill before GA.
- `portal_summary` is the **browse-panel gate**: the skill appears in the portal's Skills panel only if this is set, and its value is the user-facing summary shown there.
- `portal_starter` is the **empty-page gate**: it additionally surfaces the skill as a "What would you like to do?" starter row. Starters are a subset of the browse panel — `portal_starter` without `portal_summary` is ignored (the skill is excluded everywhere and a warning is logged). `hidden` skills never appear in the portal.

### Skill-Requested Tools

Every session starts with the default tool set — `glob`, `grep`, `read`,
`edit`, `write`, `bash`, `load_skill`, `web_fetch`, `delegate`, `schedule`,
and `attach`. Skills can declare **additional** opt-in tools that only
become available once the skill is loaded. Add a `tools` field to the
frontmatter:

```yaml
---
name: balance-sheet
description: Track and report on the owner's balance sheet
tools: portfolio
---
```

When the agent loads this skill via `load_skill`, the listed tools are added to the agent's tool set for the remainder of the session. This keeps the default tool set lean while allowing skills to unlock capabilities they need.

**Available opt-in tools:**

| Tool | Unlocked by | Description |
|------|-------------|-------------|
| `portfolio` | `balance-sheet` | `{action, args}` interface to the SQLite balance-sheet engine — holdings, trades, net worth, snapshots. |
| `crm` | `crm` | `{action, args}` interface to the SQLite lead/pipeline engine — leads, stages, interactions. |
| `to_audio` | `conversation-to-audio` | Rewrite text into a spoken-word script and synthesize an MP3 via OpenAI TTS, registered as a response attachment. |

## Personas

A persona is a deployment bundle: an optional absolute skill allowlist and a
`prompts/` directory layered on top of `context/identity.md` in the system
prompt. Select one with `CURUNIR_PERSONA=<name>`. Unset falls back to
`personas/default/`, which ships the full skill catalog and the baseline
behavior prompt — so unset is itself a persona, not a special case. Core
tools are universal; personas curate skills, not tools.

Four bundles ship today:

| Persona | What it is |
|---------|------------|
| `default` | Full skill catalog, no allowlist, baseline behavior prompt. |
| `finance` | Local, private personal-finance assistant — capital allocation, position tracking, investment-thesis lifecycle, tax strategy. |
| `marketing` | Go-to-market assistant — product onboarding, ICP & positioning, GTM planning, competitive intelligence. |
| `companion` | Direct, accountability-focused life coach / confidant with memory-driven continuity. |

Each specialty bundle adds its own domain + guardrails prompts on top of
`context/identity.md`, declares the API key *names* it expects (values stay
in `.env`), and ships a `README.md` plus a `.env.<name>.example`. Every
bundle carries the same no-general-knowledge guardrail: external factual
claims must be grounded in a tool or skill result, not recalled from
training.

Some persona bundles also enable **modules** — vertical UI surfaces gated on
the allowlist (`src/modules.py`). The local console's Balance Sheet tab
appears only when the persona allowlists `balance-sheet`; the CRM tab only
when it allowlists `crm`. Gated REST endpoints 404 on personas that don't
own them.

```bash
cp personas/finance/.env.finance.example .env
CURUNIR_PERSONA=finance python run.py
```

## Containers: several agents in one process

A process is a **container**; it can host several agents, each a persona
with its own private context (identity, memory, conversations, schedules)
under `context/agents/<name>/`, sharing `context/` for deliverables,
uploads and the usage ledger. Describe the set in a manifest and point
`CURUNIR_CONTAINER` at it (`container.example.yaml` is a commented copy):

```yaml
name: home
agents:
  - name: everyday
    persona: default
    context: .          # the legacy agent keeps context/ itself: nothing moves
    default: true       # gets every message that names no agent, and email
  - name: finance       # persona finance, context/agents/finance/
inbound: [user]
outbound: [user]
```

Without `CURUNIR_CONTAINER`, the process is a one-agent container built from
`CURUNIR_PERSONA`, exactly as before. Inside a multi-agent container:

- Every channel frame may carry `agent: <name>`; a missing field means the
  default agent, so existing clients keep working. the local console shows an agent
  picker in its header (per-agent chat, memory, schedules and module tabs).
- A long turn in one agent no longer blocks the others: each agent has its
  own worker and queue.
- Agents can **ask** each other. `ask_agent` appears as a tool only in a
  multi-agent container; the sibling answers with its own persona, skills
  and memory in a throwaway session that is never persisted, and the answer
  comes back as the tool result. Sibling answers cannot recurse.
- Agents can **hand off** to each other. `handoff` transfers a request a
  sibling should own: the sender writes a brief (never the transcript), the
  sibling opens a new saved conversation with the user, and the local
  console offers "Continue with <agent>". On channels with no agent picker
  (email, portal, WebSocket) a sibling handoff is refused and the agent consults
  instead. A persona's `handles:` line (or the per-agent override in
  `container.yaml`) tells siblings when to route to it.
- `python -m src.usage --by agent` breaks the token ledger down per agent.

The inbound/outbound lists and `peers` describe messaging *between*
containers (`docs/agents-and-containers.md`): `handoff` reaches a container
the `outbound` list names, and the peer listener accepts the ones `inbound`
names.

## Evals

Two harnesses live in `eval/`, both driving a running instance over
`ws://localhost:8765`.

**Capture-only suites** send a list of prompts and record whatever comes
back — no grading:

```bash
# Core capabilities (tool use, planning, memory, instruction following)
python eval/run_evals.py

# Advanced (web search, deep research, delegation, cross-skill orchestration)
python eval/run_evals.py --file eval/advanced_evals.md

# Cap iterations per prompt
python eval/run_evals.py --max-loops 20

# Against a remote instance
python eval/run_evals.py --host myserver.example.com --port 8765
```

Results land in `eval/eval_results/` as timestamped JSON including the model
name, all prompts, responses, and tool calls.

- `eval/simple_evals.md` — core capabilities (no API keys needed)
- `eval/advanced_evals.md` — skills like web-search, deep-research, and delegation (requires `BRAVE_API_KEY` and network access)

**Graded suites** add pure-function graders plus an LLM judge (a separate
model from the system under test) and emit a self-contained interactive HTML
report. The persona-agnostic engine is `eval/harness/` (`graders.py` +
`runner.py`); a suite is one entry in `eval/suites.py`:

```bash
python -m eval run finance --model <id>    # ~34 graded finance tasks
python eval/harness/test_runner_sync.py      # zero-cost frame-sync regression
```

Position-tracking tasks seed `eval/finance/fixtures/portfolio.sql` into
`context/memory/` and restore on exit, and are anchored against the same
portfolio CLI the agent uses so grader and agent can't drift. See
`eval/finance/README.md`.

## Configuration

Configuration is handled via `src/config.py`:

| Setting | Default | Description |
|---------|---------|-------------|
| `model` | `anthropic/claude-sonnet-4-20250514` | LLM model (any LiteLLM-supported model) |
| `max_iterations` | `200` | Max tool-calling rounds per turn |
| `max_history_chars` | `250000` | Conversation history limit; lower for small-context models |
| `max_tool_result_chars` | `100000` | Per-tool-result truncation cap (≈25k tokens) so one oversized `read`/`bash` can't poison the session |
| `read_gate_bytes` | `50000` | No-`limit` reads above this return a document card or head preview instead of the full body (`0` disables) |
| `persona` | `default` | Persona bundle under `personas/` (`CURUNIR_PERSONA`) |
| `identity_file` | `./context/identity.md` | Path to persona file |
| `context_dir` | `./context` | The agent's private context (identity, memory, conversations, schedules, user skills) |
| `shared_dir` | `context_dir` | The container's shared area (workspace, uploads, usage db, pairing token, email state) |
| `skill_dirs` | `[./skills, ./context/skills]` | Directories scanned for skills in priority order (first-seen wins on name collision) |
| `vision_model` | unset | Vision-capable sidecar used when `model` is text-only (`VISION_MODEL`); use an `openrouter/...` id |
| `vision_openrouter_provider` | unset | OpenRouter provider for the vision call only (`VISION_OPENROUTER_PROVIDER`) |
| `vision_api_base` | unset | Endpoint for the vision call only (`VISION_API_BASE`); the main `API_BASE` never applies |

`identity_file`, `schedules_db`, `portfolio_db`, `crm_db` and the user
skills dir derive from `context_dir`, and `usage_db` from `shared_dir`, via
`AgentConfig.for_agent(name, context_dir, shared_dir)`; a bare
`AgentConfig()` is the same single-agent layout with every historical
default.

The LLM API key is set via the environment variable LiteLLM reads for your `MODEL`'s provider: the provider prefix in upper case plus `_API_KEY` (`OPENROUTER_API_KEY` for `openrouter/...`, and likewise for the default `anthropic/...` model). curunir reads no provider key itself. See `.env.example` for the other keys skills use.

Useful operational env vars:

- `LOG_FILE` — path to a rotating log file (10MB × 3 backups). Docker compose sets this to `/app/workspace/curunir.log` so the introspection skill can read agent activity.
- `LOG_LEVEL=DEBUG` — verbose agent tracing.

Per-call token usage and cost are persisted to `context/usage.db` (SQLite). Inspect with:

```bash
python -m src.usage --window 7d
```

## License

TBD
