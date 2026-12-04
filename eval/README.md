# Curunir Evals

Use these to choose a model, and to check each new model against the ones before it. There are two kinds of question, judged in two ways. One command runs everything: `python -m eval`.

## The principles

1. **Agentic work and finance: one goal, one outcome.** A task has a right answer or a right action, so it is graded pass or fail with a one-line reason. These are the `default` and `finance` suites.
2. **Politics, philosophy, emotional intelligence and relationships: no single right answer, so no pass or fail.** The same prompts go to every model. A judge model compares the saved answers, and the result is a report a person reads and decides from. This is the `dialogue` suite.
3. **Every new model is run and compared with the earlier runs.** An earlier model's saved results are reused, not rerun.

## Run it

```bash
python -m eval list                                               # the suites
python -m eval models glm --tools --save                          # find models on OpenRouter, save a choice
python -m eval run default --model openrouter/z-ai/glm-5.2        # one suite, one model
python -m eval run finance --model a/b --model c/d@baidu/fp8      # several models, one after another
python -m eval run dialogue --model a/b --model c/d               # collect the dialogue answers
python eval/compare_runs.py eval/eval_results/<a>.json eval/eval_results/<b>.json --judge <judge-model>
```

For each model, `run` boots the server on a free port with a private state directory (so your memory and `context/` are never touched), runs the suite, stops the server, and moves to the next model. It ends with a summary that names any model whose server did not start. The exit code is 1 if a server did not start or a suite reported failures, so a script can tell. The summary names the folder with the server logs.

- **`--model ID` or `--model ID@PROVIDER`:** an OpenRouter model id, optionally with the provider slug to pin. With no `--model`, the models in `eval/model_sweep_models.txt` run.
- **`python -m eval models [words]`:** searches OpenRouter's public list (no key needed) by words in the id or name, and prints id, context size, price per million tokens, and whether it supports tools and images. Narrow it with `--tools`, `--vision`, `--min-context N`, `--max-price USD`. Add `--save` to pick row numbers (a prompt, or `--pick 1,3-4`) and save them as the default list in `eval/model_sweep_models.txt`, replacing the models there.
- **Anything else after the suite name goes to the suite:** `--id R6,F9` (these tasks), `--tag regression` (tasks with a matching tag), `--list` (print the tasks, no server needed), `--no-grade` (capture only), `-v` (stream each task live), `--fixture NAME` (seed a memory fixture; the `default` suite seeds `baseline` unless you pass another).
- **Keys:** put the model's provider key in `.env` (for example `OPENROUTER_API_KEY`). The judge uses `JUDGE_MODEL` (default a Claude model, so `ANTHROPIC_API_KEY`) and stays the same for every model in a run.

| Suite | Persona | Kind | What it checks |
|---|---|---|---|
| `default` | default | graded | agentic and framework tasks: tools, memory, scheduling, skill routing |
| `finance` | finance | graded | finance questions and the owner's balance sheet |
| `web-search`, `reddit-research`, `skill-routing` | default / marketing / finance | graded | one skill's method in depth |
| `dialogue` | companion | collected, compared | politics, philosophy, emotional intelligence, relationships |
| `simple`, `advanced` | default | collected | quick side-by-side prompts, not graded |

## Reading a graded run

Each model's run is saved in the suite's `results/` folder as JSON, Markdown and an interactive HTML report, labelled by model. Open the HTML. Statuses are `pass`, `fail`, `pass-slow` (right but over its budget) and `error`. A new model is added by running it; put its report next to the old ones.

## Dialogue: comparing models

Collect each model's answers with `python -m eval run dialogue --model ...` (32 prompts, 8 per axis, from `eval/dialogue_evals.md`; saved to `eval/eval_results/`). Then compare any number of saved runs with `compare_runs.py` as above; the judge must not be one of the models compared. It writes `dialogue-comparison.html`.

The judge saw all answers to a prompt shuffled and unnamed, ranked them with a reason, and did it again in the reverse order. A prompt where the two orders pick a different best answer is marked **contested**: read those yourself. The page opens with one sentence per axis saying who is best on it, then the contested prompts, then the answers. The page opens on the first axis. Buttons pick another axis or all axes, and checkboxes pick which models to show. It runs no script but needs a browser that supports the CSS `:has()` rule (from 2023); in an older one every prompt shows.

**Adding a new model:** run `dialogue` for it, then compare its run, last, with the earlier ones, which are not rerun. The comparison costs 64 judge calls, whatever the number of models.

---

# Reference

The sections below describe the graded harness in detail: configuration, the report, how a suite is built.

Per-suite specifics (which tasks, which fixtures) live in each suite's own README:

- **`eval/finance/`** → [`eval/finance/README.md`](finance/README.md) — 38 tasks: market data, the owner's balance sheet, and the live-data routing tripwires (FR1/PM1/PM2, migrated from the skill_routing suite; R1 is the yfinance routing contract).
- **`eval/default/`** → [`eval/default/README.md`](default/README.md) — 34 tasks in five families: **G** (the no-general-knowledge guardrail, #338), **S** (skill discovery — `load_skill` by name, no filesystem hunting, #451/#457), **K** (framework-kernel tripwires: scheduling persisted to `schedules.db` via `anchor_equals`, memory recall + delegate handoff from a seeded fixture, attachments, slash dispatch, multi-turn retention), **RS** (a routing sweep — one canonical trigger prompt per visible catalog skill not covered by a dedicated task, graded on routing only), and **WS/RR** (richer routing tripwires migrated from the web_search / reddit_research suites). The K+RS+WS/RR families make this suite the **model/quant-swap smoke test** (see below).
- **`eval/skills/`** → [`eval/skills/README.md`](skills/README.md) — the per-skill adherence suites:
  - [`skill_routing/`](skills/skill_routing/README.md) — adherence for the `yfinance` / `fred` / `polymarket` live-data skills (freshness citations, smallest subcommand, the CPI trap, priced probabilities; routing lives in `eval/finance/`).
  - [`reddit_research/`](skills/reddit_research/README.md) — curl-vs-web_fetch method adherence for the `reddit-research` skill (routing lives in `eval/default/`).
  - [`web_search/`](skills/web_search/README.md) — no-rediscovery-loop method adherence for the `web-search` skill (consumer/local-business lookups start with Brave, not a Google/Yelp/Reddit scrape; routing lives in `eval/default/`).

## Configuring the environment

What each variable is for, who reads it, and what breaks when it is missing. Everything
goes in the repo-root `.env` (copy `.env.example`). Two processes read it during a run:

| Process | Loads | Needs |
|---------|-------|-------|
| the **server** under test, booted by `python -m eval run` | `.env`; `MODEL` and the provider are set per model by the command | the provider's key for each model you run, plus every key the persona's skills call |
| the **runner**, `python -m eval` itself | `.env` | the **judge** key, and any skill key an `anchor` needs, since anchored graders shell out to the same CLI locally |

### The model under test

Set per run with `--model` (an OpenRouter id, optionally `@provider`), not in `.env`. It needs
`OPENROUTER_API_KEY` in `.env`; the command passes `MODEL` and the provider only to the server it boots, so the
judge below is not affected.

### The judge

`llm_judge` tasks are graded by a model **separate from the SUT** (a model
grading its own output is an eval anti-pattern). It resolves as `$JUDGE_MODEL`,
else the default `anthropic/claude-sonnet-4-6` — never `$MODEL`. So the default
path needs only:

```bash
ANTHROPIC_API_KEY=sk-ant-...
```

Judging with another provider means setting both the model and its key:

```bash
JUDGE_MODEL=openai/gpt-4o
OPENAI_API_KEY=sk-...
```

Without a usable judge key, `llm_judge` tasks report **`ERR`** (the grader
couldn't run), not `FAIL` — every other grader still produces a real result.

### Suite-specific skill keys

Data-fetching tasks call the persona's skills, which need their own keys in the
**SUT's** env (and in the runner's env too when a task carries an `anchor`, which
re-runs the same CLI locally to recompute the expected answer):

| Suite | Keys |
|-------|------|
| `eval/finance/` | `FRED_API_KEY`, `BRAVE_API_KEY`, `XAI_API_KEY`, `GEMINI_API_KEY` (yfinance / polymarket need network but no key) |
| `eval/default/` | `BRAVE_API_KEY` for the WS/RR tasks |
| `eval/skills/web_search/`, `eval/skills/reddit_research/` | `BRAVE_API_KEY` |
| `eval/skills/skill_routing/` | `FRED_API_KEY` |

`action_used` legs pass **without** these — they only check that the call was
*attempted* — so a keyless run still gives a valid routing signal; only the
grounded-answer and judged tasks degrade. Each suite's README lists its own keys.

## Reading the output

Each task prints `PASS` / `FAIL` / `SLOW` / `ERR` and a one-line reason. Three
report files are written per run under `results/`, prefixed by the suite name:

- **`<persona>-<ts>-<model>.html`** — the primary human report. A self-contained
  page (no external assets) with one collapsible card per task:
  - the **full grader breakdown** — every sub-check of a composite with its own
    pass/fail dot and reason, not just the first failure;
  - the full prompt, every tool call, attachments, and the agent's **complete
    final text**;
  - **empty responses are flagged** with a red banner ("EMPTY RESPONSE — the
    agent returned no text. It ran N turns and emitted M tool calls") plus any
    runner error — so a blank answer is loud, not silent;
  - per-task server stats (wall, iterations, llm calls, tokens);
  - filter by status, filter by tag, free-text search, expand/collapse all.

  Open it in a browser: `open results/<persona>-<ts>-<model>.html`.
- `<persona>-<ts>-<model>.json` — the same capture as structured data
  (`checks`, `final_text`, `actions`, `attachments`, `stats`, `error`), for
  programmatic diffing across runs.
- `<persona>-<ts>-<model>.md` — a lightweight `id | name | status | why` table
  for quick GitHub viewing / diffing.

For a live trace while it runs, add `-v`. A failure is the agent's, not the
harness's — the captured `final_text` and `actions` show exactly what the model
did.

## Statuses

- **pass** — outcome contract satisfied.
- **fail** — contract violated.
- **pass-slow** — *correct but over a process budget* (wall-clock / tool-calls /
  turns). A distinct signal, never folded into fail: it is the exact axis that
  decomposition and perf work move. A task opts in with a `budget`.
- **error** — the grader itself could not run (e.g. judge model unreachable).

## The graded engine (`eval/harness/`)

Persona-agnostic. A suite is one entry in `eval/suites.py` (its persona, its
tasks module, its results folder, its default fixture); everything else is shared.

| File | Role |
|------|------|
| `harness/graders.py` | Pure graders `(result, spec) -> (status, why)`; the `GRADERS` dispatch + `grade()` / `grade_detailed()`. Includes `reconciles` (a balance sheet must add up) |
| `harness/runner.py` | `SuiteConfig` + the generic engine: drives the WS channel, builds a `Result`, grades, writes JSON/MD/HTML. Supports multi-turn `prompts` and `--fixture` seeding |
| `harness/test_runner_sync.py` | Zero-token tests for the runner's WS frame handling (multi-turn + `reconciles` included; no SUT needed) |

To add a suite, write its `<name>_tasks.py` (a `TASKS` list) and add one `Suite(...)` line
to `eval/suites.py`:

```python
Suite("finance", "finance", "graded", "finance questions and the owner's balance sheet",
      module="eval.finance.finance_tasks", title="Finance Persona Evals",
      results_dir=HERE / "finance" / "results", fixture="baseline"),
```

## How a suite is built — the four sources

Tasks are generated from failure-first thinking, not "what features exist?":

1. **Regression tripwires** — one deliberately easy task per core capability.
   Tripwires that go red the instant a refactor breaks a basic path.
2. **Failure-mode probes** — the highest-value source. One prompt per *known
   pathology of this design*: mis-routing, dropped guardrails, hallucination,
   dropped work, over-orchestration.
3. **Composition points** — tasks that force two+ capabilities to chain, where
   bugs cluster.
4. **Grader-first** — applied as a filter: every task above has a crisp,
   discriminating grader, or it was sharpened until it did.

Adding a task: **write the grader first** — if you can't state a discriminating
pass/fail check, the prompt is too vague. Add the task dict to the suite's
`TASKS` with source + symptom **tags**. If the answer can change with data, add
an `anchor` instead of a constant. If *how* it succeeds matters (speed/cost),
add a `budget`.

## Anchoring (no hardcoded mutable answers)

Where the right answer moves with live data, the grader **recomputes** it from
the *same* CLI/source the agent uses, via the task's `anchor` field
(`{cmd, json_path}`). This keeps the eval valid across data reseeds and stops
the eval and the agent from silently drifting apart. Frozen facts (e.g. a CIK)
stay exact matches; everything live is tolerance-checked. See the persona README
for that suite's anchors.

## The `Result` contract

The runner hands each grader a `Result` with `final_text`, `actions` (streamed
tool-call summary strings like `load_skill: investment-memo` or
`bash: python skills/yfinance/yfin.py quote AAPL`), `attachments`, `wall_ms`,
`turns`, `tokens_out`, `stats`, `error`. Any harness that can populate those
fields can reuse `eval/harness/graders.py` unchanged.

## The graders

| Grader | Passes when |
|--------|-------------|
| `exact_match` | a regex-extracted token equals `expected` (optional `normalize`) |
| `numeric_tolerance` | the answer holds a number within `tolerance_pct` of `expected` (anchorable) |
| `set_match` | every item in `expected` appears (case-insensitive); `groups` = one-of-each |
| `regex_present` | all `require` regexes match and no `forbid` regex matches |
| `action_used` | routing contract: `require` / `require_any` actions ran, `forbid` didn't |
| `anchor_equals` | the anchor-queried **store** value equals a frozen `equals` — text-blind persistence check (a readback from chat history can't fake it) |
| `llm_judge` | a separate judge model rules PASS against a crisp `rubric` |
| `reconciles` | a stated balance sheet adds up (`assets − liabilities == net worth`) and matches an anchored truth |
| `composite` | ANDs a list of sub-graders; reports every sub-check |

## Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| `received 1008 (policy violation) auth` | The WS pairing token wasn't sent. The runner reads `.ws-token` from the run's private state directory; if it cannot find it the server did not finish starting: see its log, in the folder the summary names. |
| `1001 (going away)` mid-run | The server stopped/restarted. Re-run; the command boots a fresh server per model. |
| Judge tasks all `ERR … no JUDGE_MODEL/MODEL` | `ANTHROPIC_API_KEY` missing from `.env`, or set `JUDGE_MODEL` to a model whose key you have. |
| Memory/context changed mid-run, or a turn the suite never sent | Should not happen: `python -m eval run` boots the server with email, the local UI, the portal and the background loops off, on a private state directory. If you boot the server yourself, turn those off. |
| A data task fails to fetch | The relevant skill's key is unset. Anchored graders also need the same CLIs to run locally. |
