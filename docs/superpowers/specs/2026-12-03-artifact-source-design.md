# Artifact source: which session made each generated file (#661)

Design note, agreed with the architect in board thread 23160 (message 23172).

## Problem
`/api/files` lists everything under `context/workspace/generated/` with no link to a conversation. The new web UI needs a card in the reply that made a file, a per-chat file count, and a "came from" chat on each library row.

## Decision
- A sidecar index, `generated/.artifacts.jsonl`, owned by `src/artifacts.py`. Append-only, one line per file: `relpath`, `session_id`, `tool_call_id`, `ts`. The first line for a path wins. A dotfile, so the listing already skips it. No new store, no new tool argument.
- `Agent._run_tool_call` makes one call after each tool call. Only two tools create files: `write` records its exact path, and `bash` records every unrecorded file changed during the call. `edit` and `attach` record nothing, so an old file is never stamped with the chat that merely touched it.
- The session is the user's turn (`current_turn`) when set, so a file written by a `delegate` or `ask_agent` sub-agent belongs to the user's chat, not the sub-agent's throwaway id. A scheduled run records its own `sched:...` session.
- `readers.generated_files` joins the index: each row gains `session_id`, `tool_call_id`, `created_at`, all `null` for a file made before this change. `GET /api/files?session_id=` filters to one session. The message that made a file is found by `tool_call_id`, which the transcript already holds.

## Accepted limits
- Two sessions running `bash` at the same moment can be misattributed. `write` is exact.
- A file that is rewritten under a name already in the index keeps its first source, so a reused file name shows the chat that first made it.
- The portal has no file listing or download yet. That is separate work.
