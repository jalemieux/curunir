# Memory System

This directory is your persistent memory. It holds three kinds of
information, kept in separate files so they don't bleed into each other:

1. **Owner facts** (`{{shared}}/profile.md`) — who the user is. This one
   file lives outside this directory and is shared by every agent in the
   container; it is already in your prompt.
2. **Owner preferences** (`preferences.md`) — how the user wants to work.
3. **Your own realizations** (`core-insights.md`) — what you have
   learned about yourself.

Your seeded persona — voice, perspective, boundaries, self-image — is
**not** in memory. It lives in `../identity.md` and is loaded into the
system prompt every turn.

The rules for using this memory (where to look, searching, registering new files,
routing) ship with the framework and are in your prompt. This file holds only
your own two lists, which you edit: where to look first, and the taxonomy.

## Where to look first

When the user asks "who am I?", "what do you know about me?", or anything
that requires knowing the owner — **always** read these in order before
responding:

1. `{{shared}}/profile.md`
2. `user.md`
3. `preferences.md`
4. `projects.md`
5. `tasks.md`
6. `people/*.md`

## Taxonomy

| File / dir | Purpose |
|---|---|
| `{{shared}}/profile.md` | Shared across agents, outside this directory. Owner identity facts: name, pronouns, family, role, contact, addresses, medical notes |
| `user.md` | What the user told you, specifically, beyond the shared profile. Already in your prompt when it exists |
| `preferences.md` | Owner's working style: response length, citation conventions, consent boundaries, tool prefs |
| `core-insights.md` | Your own accumulated realizations about how you operate |
| `projects.md` | Current projects with status, architecture, relationships |
| `tasks.md` | Open items needing resolution; unresolved questions; TODOs |
| `people/` | Colleagues, teams, contacts (one file per person, lowercase-hyphenated) |
| `archives/conversations/YYYY-MM-DD-topic.md` | Dated conversation summaries |
| `summaries/timeline.md` | Auto-maintained chronological list of all archived conversations |
| `summaries/topics/<slug>.md` | Auto-maintained: archives that touched the entity named by `<slug>` |

All paths in the table above are relative to this directory, except the
shared profile, which is at `{{shared}}/profile.md`.
