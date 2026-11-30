# Memory instructions: repo-owned, not seeded

Issue #629. Board thread 21858 (origin 21822). Agreed by jac in message 21860.

## Problem

`context.default/memory/README.md` is copied into `context/memory/README.md`
once and never overwritten (`bootstrap_context`). `build_memory_block()` and
`_extract()` in `src/memory_extractor.py` read that copy. A fix to the routing
rules (PR #625 for #624) therefore reaches new installs only.

The file mixes two owners. The repo owns the instructions: "Where to look
first", the search rules, "Workflow", "Best Practice" and "Routing for the
extractor". The agent owns the Taxonomy table, because "Register" tells it to
add a row for each new memory file.

## Decided

1. **One shared repo file.** The instructions move to
   `src/agent/memory_instructions.md` (see Path). It is read from the repo at boot, never copied into `context/`, so every
   agent in every deployment gets the current text on its next session. One
   copy, not one per persona.
2. **The README keeps the Taxonomy table and the owner's rows.** It starts with
   a one-line pointer to the instructions.
3. **One-time cleanup of old READMEs.** At bootstrap, a README that still holds
   the old instruction sections loses them and keeps the Taxonomy table. Without
   this the prompt carries both texts and they can contradict.

## Change

- New file `src/agent/memory_instructions.md`, read by a helper `load_memory_instructions()` next to
  `build_memory_block()` in `src/agent/system_prompt.py`.
- `build_memory_block()` puts the instructions first, then the README, the
  shared profile and `user.md`. Path placeholders (`{{shared}}`) render as today.
- `_extract()` prepends the same text to `memory_taxonomy`, because the
  extractor takes its routing rules from the README today and would lose them.
- `context.default/memory/README.md` is cut to the intro, the pointer and the
  Taxonomy table.
- `bootstrap_context` gains a step that rewrites an existing README once. It
  cuts every section that is not the intro or `## Taxonomy`, and only when the
  README still has the old `## Where to look first` heading. A README already in
  the new shape is untouched, so the step is idempotent. It keeps the original
  as `README.md.legacy`, as `bootstrap_shared` does for the profile. Nothing is
  deleted.

## Why not a version stamp and re-seed

The agent edits the README, so a merge can conflict, and every later change
needs a version bump.

## Path

`context.default/` is the seed directory and `bootstrap_context` copies
everything in it, so the instructions cannot live there. `src/agent/` is shipped
by the Dockerfile's `COPY . .`.

## Tests

- `build_memory_block()` returns the instructions even when the seeded README is
  the old full copy or is missing.
- The cleanup keeps Taxonomy rows the agent added, is idempotent, and writes
  `README.md.legacy`.
- `_extract()` prompt still contains the routing rules.

## Out of scope

The recall tool and embedding index from #624.
