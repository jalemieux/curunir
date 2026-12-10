# The curator

The curator keeps the common corpus: short facts and preferences that every agent of one instance reads. It is plain code in the container process (`src/curator/`), with no model and no tools. The design is `docs/design/common-corpus.md`.

It is off unless the container manifest says `curator: true`. It refuses to start unless every agent's fs tools refuse its directory (`require_isolation`). The per-agent OS users for bash (issue 2 of the corpus work) join that check when they land.

## What it holds

- `<context root>/.curator/` is private to the curator. Mode 0700; owned by the user that runs the process, which is root in the container. It holds `proposals.db` and `repo/`.
- `proposals.db` (SQLite, `secure_delete` on): proposals in the states pending, merged and rejected. Pending and rejected text is deleted after 24 hours, at start and then every hour. A merged row keeps no text.
- `repo/` is a git repository of merged entries only: one file for each entry, one commit for each merge. The commit message has the entry id, the date and the container name, never the text or any conversation. It has no remote and is never mirrored.
- `<shared>/corpus/common-corpus.txt` is the published file: a version line, then one `- entry` line for each entry. It is written to a temporary file and renamed. Mode 0644.

## Rules for a proposal

About 200 characters, one line of plain text. No URL or domain, email address, phone number, or key-shaped string. Nothing that imitates prompt delimiters or a speaker label. An IP address, a line or paragraph separator and an unassigned character are refused too. Words from credentials, health, money, children and other people's details are refused. The word list is a first filter; the user's confirmation of every entry is the safeguard. At most 10 pending proposals for each agent, 100 entries and 8 KB for the file.

## Not here yet

The label step, the propose tool, the confirmation, retiring an entry and reading the file into the prompt are later issues. Nothing calls `submit` or `merge` yet.

## Purge history by hand

A retired entry stays in the history (decision 5 of the design note). The owner can remove an entry from the history, outside the product, with the container stopped:

```
cd context/.curator/repo && git filter-branch -f --index-filter 'git rm -q --cached --ignore-unmatch entries/<id>' -- --all && rm -rf .git/refs/original && git reflog expire --expire=now --all && git gc -q --prune=now
```

Remove the file `entries/<id>` from the working tree too. The curator republishes the file at the next start.
