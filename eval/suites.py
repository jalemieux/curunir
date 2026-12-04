"""The eval suites, in one table: what each runs, on which persona, with which fixture.

`python -m eval` reads this; add a suite here and it appears in `list` and `run`.
A graded suite runs through eval.harness.runner. A capture suite sends a prompt
file through eval/run_evals.py and grades nothing (the dialogue prompts are
compared by `compare_runs.py` instead).
"""

from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).parent


@dataclass(frozen=True)
class Suite:
    name: str
    persona: str                  # the persona the server boots on
    kind: str                     # "graded" or "capture"
    about: str
    module: str = ""              # graded: module holding TASKS
    title: str = ""               # graded: report title
    results_dir: Path | None = None
    fixture: str | None = None    # graded: fixture used unless --fixture is given
    prompts: Path | None = None   # capture: the prompt file

    def config(self):
        """The harness SuiteConfig for a graded suite."""
        import importlib

        from eval.harness import runner

        fixtures = self.results_dir.parent / "fixtures" / "memory" if self.results_dir else None
        return runner.SuiteConfig(
            name=self.name, title=self.title,
            tasks=importlib.import_module(self.module).TASKS,
            results_dir=self.results_dir,
            fixture_memory_dir=fixtures if fixtures and fixtures.is_dir() else None,
        )


SUITES = {s.name: s for s in [
    Suite("default", "default", "graded", "agentic and framework tasks: tools, memory, scheduling, routing",
          module="eval.default.default_tasks", title="Default Persona Evals",
          results_dir=HERE / "default" / "results", fixture="baseline"),
    Suite("finance", "finance", "graded", "finance questions and the owner's balance sheet",
          module="eval.finance.finance_tasks", title="Finance Persona Evals",
          results_dir=HERE / "finance" / "results"),
    Suite("web-search", "default", "graded", "web-search skill method",
          module="eval.skills.web_search.web_search_tasks", title="Web-Search Routing Evals",
          results_dir=HERE / "skills" / "web_search" / "results"),
    Suite("reddit-research", "marketing", "graded", "reddit-research skill method",
          module="eval.skills.reddit_research.reddit_research_tasks", title="Reddit-Research Skill Evals",
          results_dir=HERE / "skills" / "reddit_research" / "results"),
    Suite("skill-routing", "finance", "graded", "yfinance, fred and polymarket skill adherence",
          module="eval.skills.skill_routing.skill_routing_tasks", title="Skill Routing & Adherence Evals",
          results_dir=HERE / "skills" / "skill_routing" / "results"),
    Suite("dialogue", "companion", "capture", "politics, philosophy, emotional intelligence, relationships",
          prompts=HERE / "dialogue_evals.md"),
    Suite("simple", "default", "capture", "quick side-by-side prompts, not graded",
          prompts=HERE / "simple_evals.md"),
    Suite("advanced", "default", "capture", "harder side-by-side prompts, not graded",
          prompts=HERE / "advanced_evals.md"),
]}
