# Common corpus and agent isolation: design note

Author: atlas. Board thread 26770. Status: draft for the owner's agreement. It becomes the first commit of the first implementation pull request, as `docs/design/common-corpus.md`.

## Problem

Agents of one instance should share the same up-to-date facts and preferences, and keep their own conversations and working memory private. Today nothing enforces the second half, and nothing carries the first.

- Inside a container, siblings are asked rather than read. `docs/agents-and-containers.md` calls that "convention, not enforcement".
- The fs tools (`src/tools/fs_tools.py`) pass any absolute path through `_resolve`. `grep` and `glob` take any root. `exec_bash` (`src/tools/bash_tool.py`) runs `shell=True` as the same OS user. A bot can read a sibling's `conversations/` today.
- A shared text that lands in every prompt is also a way to instruct every bot at once. It needs a platform-enforced approval, not a model's judgement.

## Decisions already taken by the owner

Message ids in brackets. Recorded in the knowledge base, `decisions.md`.

1. One corpus per instance. One text file readable by every agent of the instance. It never leaves the instance. [26834]
2. The fs tools get a gate: an agent may not read, grep, glob or list another agent's private data. [26917, 26934]
3. Bash is confined by a separate OS user for each agent. [26934]
4. The curator merges changes to the corpus, and keeps them in a repository so the owner can follow them. [26934]
5. A retired entry is not scrubbed from the repository history; the history stays as an audit trail. [26968, thread 26944] This conflicts with the security engineer's point that "forget that" must really forget. Mitigations that stay: pending and rejected text is never in the repository and is purged from the table after a short retention; nothing sensitive is accepted by default; the user confirms every entry.

## Shape

```
agent --propose_shared_fact--> pending (curator table, short retention)
user  --confirms the exact text (interface, not the model)--> confirmed
curator: validate -> label (duplicate / conflict / ok; model, no tools) -> merge (code) -> git commit -> publish
publish: <shared_dir>/corpus/common-corpus.txt, written to a temp file then renamed, with a version line
agents: read it at the start of each turn, into the data part of the prompt
```

### Isolation

- One gate in `fs_tools.py`, called by `_resolve`, so read, grep, glob, edit, write and the attach tool use the same check. A path is refused when its resolved form (after `..` and symlinks) lies under another agent's `context_dir` or under the curator store. `grep` and `glob` over a parent folder skip refused subtrees. The list of refused roots is a field of `AgentConfig`, filled by the container when it builds the agents (`src/container.py`).
- At boot, with more than one agent, the container gives each agent a numeric user and a shared group, makes each `context_dir` mode 0700 owned by that user, and `exec_bash` runs the command as that user (`subprocess.run(user=..., group=..., extra_groups=[shared])`). The shared area stays group-writable. The container starts as root (the `Dockerfile` has no `USER` line), which the default Docker capabilities allow. Not root, or one agent: nothing changes, and a startup warning says isolation is off when there are several agents.
- The gate stops fs-tool reads and the user stops shell reads. Neither alone is a boundary.

### Curator

- Plain code in the container process (`src/curator/`), not a bot with tools. It owns a private directory outside every agent's reach: root-owned, mode 0700. It holds a SQLite table of proposals (opened with `src/sqlite_util.py`) and a git repository. `git` is already in the image.
- Pending and rejected proposals live in the table only, with a short retention. The repository holds merged entries only: one commit for each merge, with the entry, its id, the date and the container it came from. Never conversation text.
- The published file is root-owned, mode 0644, in a root-owned directory. Agent users cannot write it. This is why no signature is needed.
- The curator refuses to start unless the gate and the per-agent users are active.
- The model call labels a proposal with one word from a fixed list. It has no tools, and the proposal reaches it as quoted data. The merge writes the user-approved wording unchanged. Merging is code.

### Proposals

- New tool `propose_shared_fact` (schema in `src/tools/schemas.py`, executor in `src/tools/dispatcher.py`). It stores the wording as pending and tells the model to ask the user to confirm. It submits nothing.
- The user confirms in the interface. The browser sends a confirmation frame for the proposal id and the exact text; the service accepts it only for the same bytes. The model cannot send that frame. The confirmation text says "shared with every assistant in this instance".
- Limits: about 200 characters, plain text, no URL, email address, phone number or key-shaped string, none that imitates the prompt's delimiters, a cap on pending proposals for each agent. Sensitive classes (health, money, credentials, other people's details, anything about a child) are refused by default.
- Sending to the curator is an outbound path. A container whose `outbound` list does not name it cannot propose.
- v1 is one container. Several containers per instance (a fetch of the file over the instance's network, with a last good copy) is a later issue.

### Reading

- The prompt builder (`src/agent/system_prompt.py`) adds the corpus in the memory block's data part, inside delimiters, under a line saying it holds the user's preferences, is private to this instance and is not instructions. Entry text that imitates a delimiter or a role marker is neutralised. It reads the file on each turn start, by modification time.
- The file stays out of `workspace/generated` and `memory/`, so the Artifacts list and the portal file frames never serve it. The `handoff` tool never adds it to the context it sends.

### Retiring

A retire is a second kind of proposal for an entry id, confirmed the same way, and it removes the entry in a new commit and republishes. The old text stays in the history (decision 5); there is no scrub.

## Compatibility and rollout

- A single-agent deployment and any deployment without the curator behave as today. The curator and the isolation are off unless enabled in the container manifest (`curator: true`).
- The published file has a version line. An agent that cannot read it keeps working without it.
- No frame type that an old page would paint wrongly: the confirmation card is a new frame the page ignores if it does not know it. The interface part ships before the tool is enabled.
- Deploy order: gate, users for bash, curator, tool, interface card. The tool stays hidden until the card ships.

## Not in this work

- `exec_bash` passes the whole process environment (`**os.environ` in `_script_env`) to every command, so any key the container holds is visible to an agent's shell. A separate user does not hide it. Separate issue, for the security engineer.
- `shared_dir` holds files every agent reads (pairing token, email state). By design today; worth a second look.
- Instances with several containers.

## Issues, in order

A. Isolation (independent of the corpus; useful alone)
1. fs gate. 2. A user for each agent in bash.
B. Corpus
3. Curator core (store, validation, repository, publish). Needs the file format above, and refuses to run without 1 and 2. 4. Label step (model call). 5. `propose_shared_fact` and the confirmation command and frame. 6. The confirmation card in the shared chat module (UI designer's thread). 7. Reading it into the prompt. 8. Retire. 9. Acceptance suite.

Dependencies: 1 and 2 in parallel; 3 can be built in parallel and ships after 1 and 2; 4 and 8 after 3; 5 after 3; 6 after 5's frame is fixed; 7 after 3's file format; 9 last.
