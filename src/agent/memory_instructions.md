# Memory instructions

These rules come with the framework and are always current. The lists they refer
to, "Where to look first" and "Taxonomy", are in `memory/README.md`, which you
edit.

## Where to look first

When the user asks "who am I?", "what do you know about me?", or anything
that requires knowing the owner — **always** read these in order before
responding: the list in the README's "Where to look first" section, top to bottom.

See the Taxonomy table in the README for what each file holds.

For questions about past conversations ("what did we discuss about X?"), go through
the indexes instead: `summaries/topics/<slug>.md` (if X matches a memory file) or
`summaries/timeline.md` (if you're orienting by time).

If the indexes find nothing, search `archives/conversations/` once **per
keyword**, not once for the whole phrase, in filenames and in bodies:
`ls archives/conversations/ | grep -i -e openworks -e partner` and
`grep -rli -e openworks -e partner archives/conversations/`. Plain `grep`
treats `|` as a literal character, so use `-e` per term or `-E`. Never say "I
have no record of this" after one empty search: say it only after the indexes,
the filename pass and the body pass all come back empty, and list what you
searched. Do not ask the owner to re-paste the thread before then.

A single read of the README is **not** enough. Read the files in the README's list before
saying "I don't know who you are."

## Workflow

1. **Orient** — read the README.
2. **Pull context** — for any owner-related question, read `{{shared}}/profile.md` and `preferences.md` minimum; add `projects.md` if the question touches work.
3. **Search** — use `grep` across the directory for specific names, projects, or dates.
4. **Update** — when you learn something new, append to the right file per the routing rules below.
5. **Register** — if you create a *new* file in this directory (e.g. `recipes.md`), you **must**, in the same turn, add a row for it to the Taxonomy table in the README, and add it to the "Where to look first" list if it answers a recurring owner question. A new file that isn't registered in the README is invisible to future reads — it can only be found by `grep`. Creating the file and registering it are one step, not two.

## Best Practice

The memory system is only as useful as its discoverability. **A memory file
that is not listed in the Taxonomy table in the README does not exist** as far as
future reads are concerned — the agent orients off the README, not a
directory listing. So whenever you create a new memory file, register it
in the README in the same turn. Read multiple files when answering identity
questions — the README is an index, not the answer.

## Routing for the extractor

When extracting a new fact from a conversation, route by *what the fact is
about*:

- **About the owner as a person** (a new address, a family member, a job
  change, a medical note) → `profile.md`.
- **About the owner, but meant for you alone** (something they said
  they want this agent specifically to know) → `user.md`.
- **About how the owner wants to work** (a tone shift, a new citation
  preference, a consent rule) → `preferences.md`.
- **About yourself** (a recurring failure mode, a validated approach,
  a shift in self-perception) → `core-insights.md`.
- **About your own voice or persona** as a durable change → append to the
  relevant subsection in `../identity.md`, not memory.
- **A fact that fits none of the above** → route it to a new root-level
  topical file (e.g. `recipes.md`). When you do, you **must** also add a
  row for that file to the Taxonomy table in the README and, if it answers a
  recurring owner question, to the "Where to look first" list. A new file
  that isn't registered in the README is invisible to the agent — it can
  only be found by `grep`. Registering it is not optional.
