# Memory System

This directory is your persistent memory. It holds three kinds of
information, kept in separate files so they don't bleed into each other:

1. **Owner facts** (`profile.md`) — who the user is.
2. **Owner preferences** (`preferences.md`) — how the user wants to work.
3. **Your own realizations** (`core-insights.md`) — what you have
   learned about yourself.

Your seeded persona — voice, perspective, boundaries, self-image — is
**not** in memory. It lives in `../identity.md` and is loaded into the
system prompt every turn.

## Where to look first

1. `profile.md`
2. `preferences.md`
3. `projects.md`
4. `tasks.md`
5. `people/*.md`

## Taxonomy

| File / dir | Purpose |
|---|---|
| `profile.md` | Owner identity facts: name, pronouns, family, role, contact, addresses, medical notes |
| `preferences.md` | Owner's working style: response length, citation conventions, consent boundaries, tool prefs |
| `core-insights.md` | Your own accumulated realizations about how you operate |
| `projects.md` | Current projects with status, architecture, relationships |
| `tasks.md` | Open items needing resolution; unresolved questions; TODOs |
| `people/` | Colleagues, teams, contacts (one file per person, lowercase-hyphenated) |
| `archives/conversations/YYYY-MM-DD-topic.md` | Dated conversation summaries |
| `summaries/timeline.md` | Auto-maintained chronological list of all archived conversations |
| `summaries/topics/<slug>.md` | Auto-maintained: archives that touched the entity named by `<slug>` |

All paths in the table above are relative to this directory (`context/memory/`).
