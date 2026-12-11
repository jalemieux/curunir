---
name: email-send
description: "Send a NEW outbound email to a recipient who is not already in the active email thread. Do NOT use to reply on an inbound email thread — the email channel replies automatically with your final assistant message."
tools: send_email
---

# Sending Email

Send a new outbound email with the `send_email` tool. It runs in the main
process, sends via Fastmail SMTP, and uses the sending inbox, credentials and
recipient allowlist from the server's settings, so you never pass credentials
and your shell never holds them.

On success it returns `{"sent": true, "id": "..."}`; on failure it returns
`{"error": ..., "hint": ...}`.

## When NOT to use this skill

If the current conversation arrived over the email channel (the user message
begins with `[channel: email, ...]`), the email channel **automatically** sends
your final assistant message as the reply in that thread. Do **not** also call
this tool — you would send two emails. Just write your reply as your normal final
response.

Use this skill only for:
- Sending a new email to a different recipient (not the inbound sender)
- Sending outbound email from a non-email session (CLI, local UI, scheduled task)

## Recipient allowlist

When `EMAIL_RESTRICT_OUTBOUND` is `true` (the default), a send to any address
not in `EMAIL_ALLOWED_SENDERS` returns an error (with no list set, every address). In practice you can
only email the user. Don't try to route around it — if a send is blocked, that's
intentional; report it and stop. Lifting the restriction is an operator action
(`EMAIL_RESTRICT_OUTBOUND=false`).

## Basic send

`send_email` with `to` (a list), `subject` and `body`.

## Long body from a file (preferred for reports / long-form)

Write the body to a file first (with the write tool), then pass `body_file`
instead of `body`. Give one of the two, not both.

## HTML body (automatic)

You do **not** need to render HTML yourself. By default the tool renders the
plain-text body — which it treats as markdown — into a styled HTML part and
sends both, so headings, bold, links, and lists display cleanly in mail clients
like Gmail. Just write markdown in `body`/`body_file`.

Pass `html_file` **only** when you need custom styling that the default
renderer doesn't provide. When set, it overrides the auto-render: `html_file`
becomes the HTML part and `body`/`body_file` the text part.

## Multiple recipients, CC, BCC

`to`, `cc` and `bcc` are lists; comma-separated values are also accepted.

## Attachments

`attach` is a list of file paths. A path your file tools may not read is refused.

## Tips

- For reports or long-form content, write the body to a file and pass
  `body_file`.
- Replies inside an email-channel thread are handled automatically; use this
  skill only for new outbound mail.
