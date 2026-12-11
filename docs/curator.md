# The curator

The curator keeps the common corpus: short facts and preferences that every agent of one instance reads. It is plain code in the container process (`src/curator/`), with no model and no tools. The design is `docs/design/common-corpus.md`.

It is off unless the container manifest says `curator: true`. It refuses to start unless every agent's fs tools refuse its directory and every agent's shell runs as its own OS user (`require_isolation`); a one-agent container cannot run it.

## What it holds

- `<context root>/.curator/` is private to the curator. Mode 0700; owned by the user that runs the process, which is root in the container. It holds `proposals.db` and `repo/`.
- `proposals.db` (SQLite, `secure_delete` on): proposals in the states pending, merged and rejected. Pending and rejected text is deleted after 24 hours, at start and then every hour. A merged row keeps no text.
- `repo/` is a git repository of merged entries only: one file for each entry, one commit for each merge. The commit message has the entry id, the date and the container name, never the text or any conversation. It has no remote and is never mirrored.
- `<shared>/corpus/common-corpus.txt` is the published file: a version line, then one `- entry` line for each entry. It is written to a temporary file and renamed. Mode 0644.

## Rules for a proposal

About 200 characters, one line of plain text. No URL or domain, email address, phone number, or key-shaped string. Nothing that imitates prompt delimiters or a speaker label. An IP address, a line or paragraph separator and an unassigned character are refused too. Words from credentials, health, money, children and other people's details are refused. The word list is a first filter; the user's confirmation of every entry is the safeguard. At most 10 pending proposals for each agent, 100 entries and 8 KB for the file.

## Proposing and confirming

`propose_shared_fact(text)` (`src/tools/shared_fact_tool.py`) stores the wording as pending and tells the model to ask the user to confirm. It submits nothing. It is offered only when the curator is on, `user` is in the container's `outbound`, and the constant `OFFERED` is true (the switch to hide it everywhere; the card, the resend on connect and the retire commit have shipped).

The worker sends the user a `confirm_shared_fact` frame (proposal id and the exact text) after the reply. The user's browser answers with the command `confirm_shared_fact` (id and the same text) or `dismiss_shared_fact` (id). Only a browser channel (`portal`, `local_web`) can send them; the model has no tool for it. `src/curator/confirm.py` checks that the proposal belongs to the agent, then `Curator.confirm(id, text)` marks it `confirmed` (with the SHA-256 of the text) only if it is pending and the text matches byte for byte. The label step runs next, and `Curator.merge` refuses any proposal that is not confirmed or whose stored text no longer matches that hash, so no caller can skip the user's approval. A proposal is answered once. A proposal remembers its conversation; when the browser asks for that conversation's history (open, reload, switch, reconnect), the card of each of the agent's still-pending proposals from it is sent again, so a card is never lost before the 24 hours are up. A duplicate, a conflict, or an unusable answer rejects the proposal and tells the user why.

## Retiring an entry

A retire is a second kind of proposal (`Curator.submit_retire(agent, entry_id)`). Its text is the entry's current wording, so the user confirms what is removed, byte for byte, by the same command as an addition. There is no label step: nothing new is added. `Curator.merge` checks that the entry still holds that wording, deletes its file and makes a new commit (`retire entry <id>`, with the id, date and container name), then republishes. The old text stays in the history, by decision (decision 5 of the design note): see below to remove it by hand. No tool lets a model ask for a retire yet.

## Acceptance tests

`tests/test_corpus_acceptance.py` holds every check of the design brief and of the security review in one file (confirmation of the same bytes, a hostile page, the label verdict, refused text, the fs gate on the store and tokens, retire, retention, the prompt, limits). One check there needs root to switch users and is skipped in a normal run, and so is the token and WebSocket check in `tests/test_isolation.py` (not in the acceptance file). Run both in the container: `docker compose exec curunir python -m pytest tests/test_corpus_acceptance.py tests/test_isolation.py -q -rs`.

## Not here yet

The card in the interface (#752) is a later issue.

## Purge history by hand

A retired entry stays in the history (decision 5 of the design note). The owner can remove an entry from the history, outside the product, with the container stopped:

```
cd context/.curator/repo && git filter-branch -f --index-filter 'git rm -q --cached --ignore-unmatch entries/<id>' -- --all && rm -rf .git/refs/original && git reflog expire --expire=now --all && git gc -q --prune=now
```

Remove the file `entries/<id>` from the working tree too. The curator republishes the file at the next start.
