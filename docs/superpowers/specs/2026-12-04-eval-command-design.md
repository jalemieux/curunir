# One command for the evals

Board thread 23440. Owner's ask: the evals take many scripts because of history; converge them into one command, with a way to pick models from OpenRouter. Architect's design view: message 23442. Owner's answers: message 23445.

## Shape

`python -m eval` with two subcommands in this change:

- `list`: the suites table (`eval/suites.py`): name, persona, kind, what it checks.
- `run SUITE [--model ID[@PROVIDER]]...`: for each model, boot the server, run the suite, stop the server, clean up. Flags it does not know pass to the suite.

The suite engines stay as they are: `eval/harness/runner.py` for graded suites, `eval/run_evals.py` for capture suites, `eval/compare_runs.py` for the dialogue comparison. The command calls them in process. The five thin runner scripts and `model_sweep.sh` are deleted, and every mention is updated.

## Lifecycle, per model

1. A private state directory, seeded from `context.eval/` (an onboarded baseline), selected by `CURUNIR_CONTEXT_ROOT` (merged in #682). The owner's `context/` is never read or written, so the fixture stash has nothing to lose on a crash.
2. A free port, never `kill_port`: the old sweep killed whatever listened on 8765, including a dev instance.
3. The server's environment carries `MODEL`, `OPENROUTER_PROVIDER` (empty if none, so `.env` is not inherited), the suite's persona, the private root and port, and the channels and loops that could act on their own switched off. `MODEL` is set only on the subprocess, so the judge keeps `JUDGE_MODEL`.
4. The client reads the pairing token from the private root (the runner and `run_evals.py` use `context_root()`), and anchors that read `schedules.db` or `portfolio.db` use it too.
5. The server is stopped and the directory removed in a `finally`. A server that does not start is a `SKIP` line in the summary, with its log path.

## Not in this change

- `models`: searching OpenRouter's public list and saving a choice. Later, as its own change. The saved selection reuses `eval/model_sweep_models.txt`.
- Folding `run_evals.py` into the graded harness. It also serves `simple_evals.md` and `advanced_evals.md`.
- Running against a server the user started (`--host`, `--port`). The command always boots its own.
