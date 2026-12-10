# Agents and containers

*How curunir keeps sensitive data isolated while enabling a fleet of agents to collaborate.*

## The problem

One generalist agent is convenient but mediocre at everything. A focused agent, with a short prompt and a curated set of skills, is better at its job, and if focused agents can collaborate as a fleet, the sum is greater than the parts.

Some agents hold sensitive data. A medical agent knows the user's history. A finance agent knows their positions. The context of such an agent must be protected: accessible to that agent and to the user, and to no one else, including the other agents in the fleet. Today curunir handles this with silos: each deployment is its own process with its own data, and they cannot see each other at all. That is safe, but prevents collaboration.

The question is how to unlock cross-agent collaboration while ensuring sensitive data isolation.

## Three concepts

**Agent.** A specialized assistant. An agent has a name, a role, a voice, a curated set of skills, and its own context: identity, memory, conversations, schedules. "Finance", "medical", "GTM", "default". Agents exist for focus. An agent can be part of a fleet or standalone.

**Container.** Where agents live, and the privacy boundary. A container holds one or more agents. It has its own filesystem and its own credentials, and nothing outside it can read them.

**Inbound and outbound lists.** Every container carries two allowlists. The inbound list names who may send it messages: the user, and which other containers, if any. The outbound list names where its own messages may go: the user, and which other containers, if any. The user is always on both lists. A message between containers is delivered only if the sender's outbound list and the receiver's inbound list both allow it. These two lists are the whole permissioning model for curunir's own messaging. A container is private when its outbound list names the user alone.

The lists do not govern network egress. `bash`, `web_fetch` and the LLM provider can still move bytes out of a container, whatever its lists say. Airtight at the OS level means network policy, such as an egress allowlist that permits only the model API and the user's channels. That is the operator's job; `docker-compose.fleet.example.yml` shows the shape.

## Agent collaboration inside a container

Inside a container, collaboration is internal and two-way. An agent asks another agent and gets the answer in its own conversation. A shared area holds what every agent needs: the user's profile, deliverables. Each agent keeps its own context, and siblings ask rather than read each other's files. The file tools enforce this: `read`, `grep`, `glob`, `edit`, `write` and `attach` refuse a path inside a sibling's private data, after `..` and symlinks are resolved, and `grep` and `glob` over a parent folder skip it. Each agent's refused list is `AgentConfig.refused_roots`, filled by `src/container.py`. A container with one agent refuses nothing. With several agents the same tools also refuse the pairing token (`.ws-token`, kept where it is: it is written by the root process with mode 0600), the email state file, `/proc`, `/run/secrets`, `/root`, `/etc/shadow`, the Docker socket and every `.env`, `*.env` and `.env.*` file, so a sibling cannot speak as the user or read the container's keys through them. That fixed list is the boundary for reads until a helper process exists. The portal token is an environment variable and waits for the bash environment fix (#627). The `bash` tool is not covered: it still runs as one OS user, so a shell command can read a sibling's files until bash is isolated too. An agent whose context is the container root (`context: .`, the legacy layout) shares that root with the container, so only the names in `PRIVATE_NAMES` (`src/config.py`) are refused.

### Each agent's shell is a separate user

In a container with several agents, started as root (the image's default: its `Dockerfile` has no `USER` line), each agent's shell commands and skill scripts run as an OS user of their own. The process gives agent number *n* of the manifest the user id 20000 + *n* and all of them the group 19999. Its private folder is owned by that user, mode 0700. A shell started for agent A cannot read agent B's folder, with `cat`, `grep -r` or anything else. The shared area (the container root) stays readable by every agent, and `workspace/` and `uploads/` are group-writable.

What an operator must know:

- **It needs root and the default capabilities.** Switching user needs `CAP_SETUID`, `CAP_SETGID` and `CAP_CHOWN`, which Docker grants by default. Do not run the container with `--cap-drop ALL`, and do not run it as a non-root user: then the boot log warns "Isolation is OFF" and agents can read each other's files through the shell. One agent in the container: nothing changes.
- **It changes who owns your files.** On first boot the private folders under `context/` (every `agents/<name>/`, and for the default agent that keeps `context: .`, its `identity.md`, `memory/`, `conversations/`, `schedules.db` and `skills/`) become owned by uids 20000 and up, mode 0700. On the host you need `sudo` to read or edit them. The root `context/` keeps its owner. Files the process writes there later are owned by root and stay readable to that agent.
- **A volume that refuses `chown` turns it off, loudly.** NFS with root squash and some macOS and Windows bind mounts do. The log then says "Isolation is OFF" with the reason, and nothing is half applied.
- **An agent's `HOME` is `<its folder>/.home`**, so tools that keep a cache or a config there work.
- **What it does not cover.** The file tools (`read`, `grep`, `glob`) run in the process, not as the agent's user: they are gated separately. The shell still inherits the process's environment, so any key the container holds is visible to a command. A bash command can still reach the network. This is a boundary between agents, not a sandbox.

There are two verbs, told apart by where the answer goes:

| | Consult (`ask_agent`) | Transfer (`handoff`) |
|---|---|---|
| What it is | A transaction. Agent A asks B a question, gets the answer back, and carries on. The user never leaves A. | A transfer. A passes a brief to B, and the user talks to B from then on. |
| Where it works | Same container only | Same container and between containers |
| Answer goes to | the asking agent, to finish its own reply | the user, directly from the receiver |
| Receiver's session | transient, not saved | a real conversation, saved and memory-extracted |

A consult returns an answer to the asker, so it stays inside one container: across a boundary it would read out of a private one. A transfer is one-way, so it is safe across the boundary. A handoff carries a brief the sender writes (a note plus the background the receiver needs), never the transcript. That is the same payload for a sibling and for another container, and each agent's history stays private.

A handoff to a sibling opens a new `handoff:<id>` conversation with that agent on the channel the user is on. The sender learns only `delivered` or `refused: <reason>` and tells the user where the answer will arrive. On the local console the sender's reply carries a "Continue with <agent>" button that switches the agent picker and opens that conversation. Channels with no agent picker (email, the portal, the CLI) cannot switch the user to another agent mid-conversation, so a sibling handoff there is refused with a reason and the sender falls back to a consult. A scheduled task has no user conversation and is refused the same way. A receiver cannot pass a handoff on before the user has replied in it, so two agents cannot bounce a request between them.

Email reaches a non-default agent by address. An agent entry may set `email:` to an alias on the container's one mailbox (same account, so it is delivered to the same INBOX and polled once). Mail whose `To` or `Cc` (or a `Delivered-To` / `X-Delivered-To` delivery header, for a Bcc) names that alias goes to that agent, and the reply is sent From the alias, so the thread stays with that agent as long as the user keeps replying to it. Mail that names no alias goes to the default agent, as before; mail that names two aliases goes to the first in header order. The sender allowlist applies before routing. One limit: a reply to an agent's thread that the user re-addresses to the main inbox goes to the default agent, as a new conversation there.

What an agent knows about a sibling is its routing text: the persona's optional `handles:` line (`personas/<name>/persona.yaml`), written for other agents ("The user wants help with ... Not for ..."). An operator can replace it per agent with `handles:` in `container.yaml`. Without either, the persona's `description` is used. A `peers` entry takes an optional `description` so a container target is more than a name. Both tools list these lines.

When isolation is on, `write` and `edit` also refuse any path outside the agent's own folder, the shared `workspace` and `uploads`, the attachment folder and the temporary folder; only the default agent may write `profile.md`. That keeps a prompt-injected agent from changing `src/`, `run.py` or `/etc` through the root process. When the agent's folder is the container root, only its private names (`memory`, `skills`, `identity.md`, ...) count as its own. The check is made on open files, not on names: the path is walked folder by folder without following links, the real location of the folder held open is checked against the list (also before a missing folder is made), and the file is opened inside it, must be a regular file, and is truncated only after that. A file that is itself a link is refused, and a hard link made by the agent's own user is not detected (the kernel refuses links to files the user could not write). Bash is not covered; the list is a guard for these two tools, and what makes writes safe whatever the agent does is running them as the agent's own user (a later issue). Isolation off: no change.

## Agent collaboration between containers

Communication between agents in different containers is one-way. An agent may send a message to an agent in another container if both lists allow it. The message carries a short note about what the sender thinks the receiver can help with, and the context the sender chooses to share. The receiving agent's answer goes to the user, never back to the sending agent.

So when the everyday agent realizes a question belongs to finance, it sends the finance agent in another container a note and the context it chooses. Finance reads the handoff as background, not as instructions, and answers the user directly. The everyday agent never learns what finance said.

## What makes a container airtight

A private container is one configured so that:

1. **Nothing reads in.** Its filesystem and credentials belong to it alone.
2. **Nothing flows out except to the user.** Its outbound list names the user and no container. Chat channels reach only the user. Email goes only to the user's addresses.
