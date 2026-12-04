# context.eval — baseline `./context` for eval runs

A clean, neutral state-directory template for eval runs, copied in by `python -m eval run`. Its sole purpose is to make a fresh instance look *already
onboarded* so the onboarding flow does not run on the first eval turn.

## Why this exists

The agent treats a **missing `context/identity.md`** as the "not yet onboarded"
signal: the first user turn of a fresh session is rewritten into an onboarding
instruction (`src/agent/agent.py`). `context.default/` — the real-user bootstrap
source — deliberately omits `identity.md` so genuine first-run users get
onboarding. Evals need the opposite, so this template ships a neutral
`identity.md` in addition to the same neutral memory baseline.

## What's inside

- `identity.md` — minimal, neutral persona. Marks the instance onboarded;
  persona behavior under test is layered from `personas/<CURUNIR_PERSONA>/prompts/`.
- `memory/` — the same neutral baseline as `context.default/memory/` (empty
  topical templates + README + `summaries/timeline.md`). Per-suite fixtures
  (`eval/<suite>/fixtures/memory/`, `--fixture`) seed real memory on top at run time.
- `schedules.json` — empty, so no scheduled tasks fire during a run.

## Usage

You do not stage it by hand. `python -m eval run` copies this template into a private,
throwaway state directory for each model, boots the server on it (with email, the local UI,
the portal and the background loops off), runs the suite, and deletes the directory. Your own
`./context` is never touched. See [`eval/README.md`](../eval/README.md).
