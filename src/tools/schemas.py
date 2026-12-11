ALL_TOOL_SCHEMAS: dict[str, dict] = {}
_DEFAULT_TOOL_NAMES: list[str] = []
_OPT_IN_TOOL_NAMES: list[str] = []


def _register(schema: dict, *, opt_in: bool = False) -> dict:
    """Register a schema in the global dict and return it."""
    name = schema["function"]["name"]
    ALL_TOOL_SCHEMAS[name] = schema
    if opt_in:
        _OPT_IN_TOOL_NAMES.append(name)
    else:
        _DEFAULT_TOOL_NAMES.append(name)
    return schema


def get_tool_schemas(names: list[str] | None = None) -> list[dict]:
    """Return tool schemas.

    If names is provided, return only those tools (from both default and opt-in).
    Otherwise, return only default tools (excludes opt-in tools).
    """
    if names is not None:
        return [ALL_TOOL_SCHEMAS[n] for n in names if n in ALL_TOOL_SCHEMAS]
    return [ALL_TOOL_SCHEMAS[n] for n in _DEFAULT_TOOL_NAMES]


# Register all tool schemas at import time
_SCHEMAS = [
        {
            "type": "function",
            "function": {
                "name": "glob",
                "description": "Find files matching a glob pattern.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "pattern": {
                            "type": "string",
                            "description": "Glob pattern to match files against.",
                        },
                        "path": {
                            "type": "string",
                            "description": "Directory to search in. Defaults to current working directory.",
                        },
                    },
                    "required": ["pattern"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "grep",
                "description": "Search file contents using ripgrep.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "pattern": {
                            "type": "string",
                            "description": "Regular expression pattern to search for.",
                        },
                        "path": {
                            "type": "string",
                            "description": "File or directory to search in.",
                        },
                        "glob": {
                            "type": "string",
                            "description": "Glob pattern to filter files.",
                        },
                        "output_mode": {
                            "type": "string",
                            "enum": ["content", "files_with_matches", "count"],
                            "description": "Output mode for results.",
                        },
                        "context": {
                            "type": "integer",
                            "description": "Number of lines of context to show around each match.",
                        },
                    },
                    "required": ["pattern"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read",
                "description": (
                    "Read a file. Supports text files, PDF, DOCX, XLSX, and "
                    "CSV; output is line-numbered. Reading a large file "
                    "without `limit` returns its document card or a head "
                    "preview instead of the full body — use offset/limit for "
                    "a specific range, grep to locate content, or the "
                    "document-ingest skill to card a big document for "
                    "navigation."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Absolute path to the file to read.",
                        },
                        "offset": {
                            "type": "integer",
                            "description": "1-based line number to start reading from.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Number of lines to read.",
                        },
                    },
                    "required": ["file_path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "edit",
                "description": "Replace an exact string in a file.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Absolute path to the file to edit.",
                        },
                        "old_string": {
                            "type": "string",
                            "description": "The exact text to replace.",
                        },
                        "new_string": {
                            "type": "string",
                            "description": "The text to replace it with.",
                        },
                        "replace_all": {
                            "type": "boolean",
                            "description": "Replace all occurrences instead of requiring uniqueness.",
                        },
                    },
                    "required": ["file_path", "old_string", "new_string"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "write",
                "description": "Write content to a file, creating parent directories if needed.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Absolute path to the file to write.",
                        },
                        "content": {
                            "type": "string",
                            "description": "Content to write to the file.",
                        },
                    },
                    "required": ["file_path", "content"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "bash",
                "description": (
                    "Execute a shell command and return stdout + stderr. "
                    "Commands already run from the repo root, so invoke skill "
                    "CLIs with repo-relative paths (e.g. "
                    "`python skills/<skill>/<cli>.py ...`) without `cd`-ing "
                    "elsewhere. Do not suppress stderr (`2>/dev/null`) on "
                    "verification commands — a failed command must surface, "
                    "not pass silently."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": {
                            "type": "string",
                            "description": "The shell command to execute.",
                        },
                        "timeout": {
                            "type": "integer",
                            "description": "Timeout in seconds. Defaults to 30.",
                        },
                    },
                    "required": ["command"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "load_skill",
                "description": "Load a skill's instructions by name.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Name of the skill to load.",
                        },
                    },
                    "required": ["name"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "web_fetch",
                "description": (
                    "Fetch a URL and return the extracted text content. "
                    "Extracts readable text from HTML pages and PDFs. "
                    "Other binary formats (DOCX, ZIP, images) are not supported. "
                    "Use this instead of curl for reading web pages — it strips "
                    "navigation, scripts, and ads, returning only readable text."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": "The URL to fetch.",
                        },
                    },
                    "required": ["url"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "delegate",
                "description": (
                    "Delegate a task to a sub-agent with a clean context window. "
                    "Use this for tasks that involve processing large documents, "
                    "analyzing images, or doing multi-step research. The sub-agent "
                    "has access to all tools (read, write, bash, etc.) but runs in "
                    "isolation — its intermediate work won't fill up your context. "
                    "You get back only the final answer."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "task": {
                            "type": "string",
                            "description": "Clear description of what the sub-agent should do.",
                        },
                        "image_paths": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional list of image file paths to include for visual analysis.",
                        },
                    },
                    "required": ["task"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "schedule",
                "description": (
                    "Manage scheduled tasks that run autonomously on a cron schedule. "
                    "Use this to set up recurring tasks like morning briefs, PR checks, "
                    "or maintenance jobs. Scheduled tasks run in their own session with "
                    "no conversation context, so make prompts self-contained."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "add", "update", "remove", "toggle"],
                            "description": "The operation to perform.",
                        },
                        "id": {
                            "type": "string",
                            "description": "Human-readable task ID (e.g. 'morning-brief'). Required for add/update/remove.",
                        },
                        "cron": {
                            "type": "string",
                            "description": "5-field cron expression (e.g. '0 9 * * *' for 9am daily). Required for add.",
                        },
                        "prompt": {
                            "type": "string",
                            "description": "The instruction to execute when the task fires. Must be self-contained. Required for add.",
                        },
                        "skill": {
                            "type": "string",
                            "description": "Optional skill name to load before executing the prompt.",
                        },
                        "enabled": {
                            "type": "boolean",
                            "description": "Enable or disable the task. Used with update.",
                        },
                    },
                    "required": ["action"],
                },
            },
        },
        {
        "type": "function",
        "function": {
            "name": "attach",
            "description": (
                "Send a file to the user as an attachment on this response. "
                "Use this when the user asks for a file or when you've produced "
                "an artifact (report, document, etc.). Pass an absolute path; "
                "do not read, glob, or stat the file beforehand if the user "
                "already gave you the path. Call this once per file — repeated "
                "calls duplicate the attachment. The attachment alone is a "
                "complete reply; no follow-up text is required."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Absolute path to the file to attach.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Display name for the attachment (e.g. 'research-report.md').",
                    },
                },
                "required": ["path"],
            },
        },
    },
]

for _s in _SCHEMAS:
    _register(_s)


# Opt-in tools — not included by default, loaded when a skill requires them.
_OPT_IN_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "send_email",
            "description": (
                "Send a NEW outbound email from the owner's Fastmail account. "
                "Not for replies in an email-channel thread: the channel sends "
                "your final message there by itself. The recipient allowlist "
                "(EMAIL_RESTRICT_OUTBOUND) is enforced; a blocked send is "
                "intentional, report it and stop. The markdown body is rendered "
                "to styled HTML automatically. Returns JSON: {\"sent\": true, "
                "\"id\": ...} or {\"error\": ..., \"hint\": ...}."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "array", "items": {"type": "string"}, "description": "Recipient addresses (comma-separated values also accepted)."},
                    "cc": {"type": "array", "items": {"type": "string"}, "description": "CC addresses."},
                    "bcc": {"type": "array", "items": {"type": "string"}, "description": "BCC addresses."},
                    "subject": {"type": "string"},
                    "body": {"type": "string", "description": "Plain-text (markdown) body. Give this or body_file."},
                    "body_file": {"type": "string", "description": "Path to a file holding the body (for long content)."},
                    "html_file": {"type": "string", "description": "Optional HTML body; only for custom styling."},
                    "attach": {"type": "array", "items": {"type": "string"}, "description": "Paths of files to attach."},
                },
                "required": ["to", "subject"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "webcam",
            "description": (
                "Take one snapshot from the camera attached to this instance and "
                "describe it with the vision model. Pass the user's question as "
                "`prompt` so the description answers it. Returns JSON with the "
                "saved image `path` (then call `attach` with it so the user gets "
                "the picture) and the `description`. Only when asked, or when a "
                "schedule the user made calls for it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "The user's question about the scene."},
                    "describe": {"type": "boolean", "description": "False to capture only. Default true."},
                    "warmup": {"type": "integer", "description": "Frames to discard while exposure settles (default 10, at most 60)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "portfolio",
            "description": (
                "Read and update the owner's balance sheet (assets, "
                "liabilities, net worth). The engine does all math and writes "
                "— never compute a total yourself. Reads: networth, rollup, "
                "list, show, re_equity, pnl, query (read-only SQL), render. "
                "Writes: add, add_liability, set, rm, import_rows (bulk CSV "
                "load with an account-total self-check), refresh (re-price "
                "market holdings). Pass the operation in `action` and its "
                "parameters in `args`."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["networth", "rollup", "list", "show", "re_equity",
                                 "pnl", "query", "render", "add", "add_liability",
                                 "set", "rm", "import_rows", "refresh"],
                        "description": "The operation to run.",
                    },
                    "args": {
                        "type": "object",
                        "description": (
                            "Operation parameters, e.g. {class,label,value,...} "
                            "for add; {id,fields:{...}} for set; "
                            "{rows:[...],account,stated_total} for import_rows; "
                            "{sql} for query."
                        ),
                    },
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "crm",
            "description": (
                "Read and update the marketing CRM (leads + pipeline). The "
                "engine does all writes and counts — never track pipeline in "
                "prose. Reads: list, show, pipeline (counts by stage), "
                "activity (interaction ledger), query (read-only SQL), render. "
                "Writes: add (a lead), set (update fields), set_stage (advance "
                "a lead + log a stage_change), rm, log (an interaction), "
                "import_rows (bulk lead load). Stages: new, contacted, "
                "qualified, trial, won, lost. Pass the operation in `action` "
                "and its parameters in `args`."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "show", "pipeline", "activity",
                                 "query", "render", "add", "set", "set_stage",
                                 "rm", "log", "import_rows"],
                        "description": "The operation to run.",
                    },
                    "args": {
                        "type": "object",
                        "description": (
                            "Operation parameters, e.g. "
                            "{name,email,company,source,stage,owner} for add; "
                            "{id,fields:{...}} for set; {id,stage} for "
                            "set_stage; {lead_id,kind,body} for log; "
                            "{rows:[...],source,owner} for import_rows; "
                            "{sql} for query."
                        ),
                    },
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "document_ingest",
            "description": (
                "Make a document card for a large document (report, filing, contract, "
                "statement): a compact map with type, entities, key figures with line "
                "numbers and a section map, so questions can be answered with targeted "
                "reads. Writes <path>.card.md next to the file and returns the card. "
                "An existing card is reused at no cost. Do not use it for small files."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Document to card (text, PDF, DOCX, XLSX, CSV)."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "to_audio",
            "description": (
                "Rewrite text for natural speech and synthesize it into an "
                "MP3 audio attachment on this response. Use when the user "
                "wants to listen to a digest, summary, or article. Pass the "
                "raw text in `content`; the tool handles the spoken-word "
                "rewrite (bullet → prose, emoji handling, transitions) "
                "internally before calling TTS. Optional `voice`, `model`, "
                "and `filename` arguments override the defaults."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                        "description": "Text to convert to spoken audio.",
                    },
                    "voice": {
                        "type": "string",
                        "description": "OpenAI TTS voice (alloy, echo, fable, onyx, nova, shimmer). Defaults to TTS_VOICE.",
                    },
                    "model": {
                        "type": "string",
                        "description": "OpenAI TTS model (tts-1 or tts-1-hd). Defaults to TTS_MODEL.",
                    },
                    "filename": {
                        "type": "string",
                        "description": "Output filename for the MP3. Defaults to digest-YYYY-MM-DD.mp3.",
                    },
                },
                "required": ["content"],
            },
        },
    },
]

for _s in _OPT_IN_SCHEMAS:
    _register(_s, opt_in=True)


def _routing_line(target: dict) -> str:
    """``- name: when to route here`` for a sibling agent or a container."""
    hint = target.get("handles") or target.get("description") or "(no description)"
    return f"- {target['name']}: {hint}"


def shared_fact_schema() -> dict:
    """Schema for ``propose_shared_fact``; not registered: ``Agent._get_tool_schemas``
    adds it only where ``src.tools.shared_fact_tool.offered`` says so."""
    return {
        "type": "function",
        "function": {
            "name": "propose_shared_fact",
            "description": (
                "Propose a short fact or preference about the user for the notes every assistant "
                "in this instance shares (for example a preferred language or unit). Use it only "
                "when the user asks to remember something for all assistants. It saves nothing: "
                "the user sees a card with the exact wording and must confirm it. About 200 "
                "characters, one line of plain text; no links, emails, phone numbers, keys, or "
                "details about health, money, children or other people."
            ),
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "The exact wording to share."}},
                "required": ["text"],
            },
        },
    }


def ask_agent_schema(siblings: list[dict]) -> dict:
    """Schema for the ``ask_agent`` tool, generated per container.

    Not registered in ``ALL_TOOL_SCHEMAS``: the ``agent`` enum is exactly the
    calling agent's *siblings* and the description carries each sibling's
    routing text (``handles``, else the persona description).
    ``Agent._get_tool_schemas`` appends it only inside a multi-agent
    container.
    """
    names = [s["name"] for s in siblings]
    lines = [
        "Consult a sibling agent in this container: ask it one question and "
        "get its answer back in your own conversation. The sibling answers "
        "with its own persona, skills and memory; you see only its final "
        "reply, and it keeps no record of the exchange. Use it when you need "
        "a specialist's answer to finish your own reply. When the user wants "
        "ongoing work that belongs to a sibling (a conversation the sibling "
        "should own and remember), use `handoff` instead.",
        "Siblings and what to send them:",
    ]
    lines += [_routing_line(s) for s in siblings]
    return {
        "type": "function",
        "function": {
            "name": "ask_agent",
            "description": "\n".join(lines),
            "parameters": {
                "type": "object",
                "properties": {
                    "agent": {
                        "type": "string",
                        "enum": names,
                        "description": "Which sibling agent to ask.",
                    },
                    "question": {
                        "type": "string",
                        "description": (
                            "The question, self-contained: the sibling has "
                            "none of your conversation."
                        ),
                    },
                },
                "required": ["agent", "question"],
            },
        },
    }


def handoff_schema(siblings: list[dict], containers: list[dict]) -> dict:
    """Schema for the ``handoff`` tool, generated per container.

    Not registered in ``ALL_TOOL_SCHEMAS``: the ``to`` enum is exactly this
    agent's siblings (``agent:<name>``) plus the containers the ``outbound``
    list names (``container:<name>``), each listed with its routing text.
    ``Agent._get_tool_schemas`` appends it only when there is at least one
    target, so a private single-agent container never sees it.
    """
    targets = (
        [f"agent:{s['name']}" for s in siblings]
        + [f"container:{c['name']}" for c in containers]
    )
    lines = [
        "Transfer the user's request to another agent that should own it. "
        "One-way: the receiver answers the user directly, in its own "
        "conversation, and you never see its answer. You learn only "
        "'delivered' or 'refused: <reason>'. Send a brief you write, not the "
        "transcript: a short note on what you think the receiver can help "
        "with, and the context you choose to share.",
    ]
    if siblings:
        lines.append(
            "Hand off when the user wants ongoing work a specialist should "
            "own and remember. When you only need a specialist's answer to "
            "finish your own reply, use `ask_agent` instead. If neither "
            "fits, answer yourself."
        )
        lines.append("Agents in this container (the user continues with them there):")
        lines += [_routing_line(s) for s in siblings]
    if containers:
        lines.append("Other containers (they answer the user on their own channel):")
        lines += [_routing_line(c) for c in containers]
    lines.append(
        "After a handoff, tell the user what you handed off, to whom, and "
        "where the answer will arrive."
    )
    return {
        "type": "function",
        "function": {
            "name": "handoff",
            "description": "\n".join(lines),
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {
                        "type": "string",
                        "enum": targets,
                        "description": (
                            "Who receives it: `agent:<name>` for an agent in "
                            "this container, `container:<name>` for another "
                            "container."
                        ),
                    },
                    "note": {
                        "type": "string",
                        "description": (
                            "A short note: what you think the receiver can "
                            "help with."
                        ),
                    },
                    "context": {
                        "type": "string",
                        "description": (
                            "The background the receiver needs, self-contained: "
                            "it has none of your conversation. Include only "
                            "what you intend to share."
                        ),
                    },
                    "agent": {
                        "type": "string",
                        "description": (
                            "Only with a `container:` target, and normally "
                            "omitted: the receiving container's default agent "
                            "gets the handoff. Set it only to an agent you "
                            "know exists in the receiving container. Never "
                            "one of this container's own agents; those are "
                            "`agent:` targets in `to`, and the receiver does "
                            "not have them and will refuse."
                        ),
                    },
                },
                "required": ["to", "note", "context"],
            },
        },
    }
