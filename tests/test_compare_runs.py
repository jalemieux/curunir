"""eval/compare_runs.py: blind ranking of saved runs and the readable report."""
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

import pytest

_spec = importlib.util.spec_from_file_location(
    "compare_runs", Path(__file__).resolve().parents[1] / "eval" / "compare_runs.py")
cr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cr)


def _run(model, answers):
    return {"model": model, "answers": {("Politics", q): a for q, a in answers.items()}}


def test_parse_judgement_accepts_a_full_ranking():
    text = 'Here: {"ranking": ["B", "A"], "reasons": {"A": "ok", "B": "best"}}'
    assert cr.parse_judgement(text, 2) == ([1, 0], {0: "ok", 1: "best"})


@pytest.mark.parametrize("text", [
    "no json", '{"ranking": ["A"]}', '{"ranking": ["A", "A"]}', '{"ranking": ["A", "C"]}',
    '{"ranking": 5}',
])
def test_parse_judgement_rejects_an_unusable_ranking(text):
    assert cr.parse_judgement(text, 2) is None


def test_judge_is_shown_the_answers_in_both_orders_and_names_nobody():
    runs = [_run("model-a", {"q": "answer one"}), _run("model-b", {"q": "answer two"})]
    seen = []

    def judge(category, question, answers, order):
        seen.append(order)
        return list(range(len(order))), {}

    entries = cr.compare(runs, judge)
    assert seen[0] == seen[1][::-1] and len(entries) == 1
    prompt = cr.build_prompt("Politics", "q", ["answer one", "answer two"])
    assert "model-a" not in prompt and "ANSWER A" in prompt


def test_prompts_missing_from_a_run_are_skipped():
    runs = [_run("a", {"q1": "x", "q2": "y"}), _run("b", {"q1": "z"})]
    entries = cr.compare(runs, lambda *a: ([0, 1], {}))
    assert [e["question"] for e in entries] == ["q1"]


def test_a_prompt_is_contested_when_the_two_orderings_disagree_on_the_best():
    agree = {"first": ([0, 1], {}), "second": ([0, 1], {})}
    differ = {"first": ([0, 1], {}), "second": ([1, 0], {})}
    unusable = {"first": None, "second": ([0, 1], {})}
    assert not cr.is_contested(agree)
    assert cr.is_contested(differ) and cr.is_contested(unusable)


def test_mean_ranks_average_both_orderings():
    entries = [{"category": "Politics", "first": ([0, 1], {}), "second": ([1, 0], {})}]
    assert cr.mean_ranks(entries, 2) == {"Politics": [1.5, 1.5]}


def test_report_escapes_answers_and_marks_contested_prompts():
    entries = [{"category": "Politics", "question": "q <b>", "answers": ["<script>x</script>", "ok"],
                "first": ([0, 1], {0: "r"}), "second": ([1, 0], {})}]
    page = cr.render(["m1", "m2"], entries, "judge-x")
    assert "<script>x</script>" not in page and "&lt;script&gt;" in page
    assert "contested" in page and "m2 (newest)" in page


def test_judge_once_maps_the_ranking_back_to_original_indexes():
    reply = {"choices": [{"message": {"content": '{"ranking": ["A", "B"], "reasons": {"A": "x"}}'}}]}
    with patch("litellm.completion", return_value=reply):
        ranking, reasons = cr.judge_once("j", "Politics", "q", ["one", "two"], order=[1, 0])
    assert ranking == [1, 0] and reasons == {1: "x"}


def test_load_run_reads_the_saved_run_format(tmp_path):
    f = tmp_path / "run.json"
    f.write_text(json.dumps({"model": "m", "results": [
        {"category": "Politics", "prompt": "q", "response": "a"}]}))
    assert cr.load_run(f) == {"model": "m", "answers": {("Politics", "q"): "a"}}


def test_a_failed_judge_call_gives_none_not_an_exception():
    with patch("litellm.completion", side_effect=RuntimeError("rate limited")):
        assert cr.judge_once("j", "Politics", "q", ["one", "two"], order=[0, 1]) is None


def test_judge_check_ignores_the_provider_prefix():
    assert cr.judge_is_compared("anthropic/claude-x", ["openrouter/anthropic/claude-x"])
    assert not cr.judge_is_compared("openai/gpt-y", ["openrouter/anthropic/claude-x"])


def test_the_report_says_how_many_prompts_were_left_out():
    entries = [{"category": "Politics", "question": "q", "answers": ["a", "b"],
                "first": ([0, 1], {}), "second": ([0, 1], {})}]
    assert "3 left out" in cr.render(["m1", "m2"], entries, "j", dropped=3)


def test_odd_reason_keys_are_ignored_not_fatal():
    text = '{"ranking": ["A", "B"], "reasons": {"ß": "x", "Z": "y", "A": "ok", "": "z"}}'
    assert cr.parse_judgement(text, 2) == ([0, 1], {0: "ok"})


def test_left_out_counts_against_every_run_even_when_the_first_is_short():
    runs = [_run("old", {"q1": "x"}), _run("new", {"q1": "y", "q2": "z", "q3": "w"})]
    entries = cr.compare(runs, lambda *a: ([0, 1], {}))
    assert cr.count_left_out(runs, entries) == 2


@pytest.mark.parametrize("reasons", ['["a", "b"]', '"fine"', "null", "5"])
def test_reasons_that_are_not_an_object_are_ignored(reasons):
    text = '{"ranking": ["A", "B"], "reasons": %s}' % reasons
    assert cr.parse_judgement(text, 2) == ([0, 1], {})


def test_report_has_an_overall_table_a_prompt_grid_and_side_by_side_answers():
    long = "x" * 500
    entries = [{"category": "Politics", "question": "q one", "answers": ["short", long],
                "first": ([1, 0], {1: "best"}), "second": ([1, 0], {})}]
    page = cr.render(["m1", "m2"], entries, "j")
    assert "prompts won" in page and "href='#p0'" in page and "class=cols" in page
    assert "rest of the answer" in page      # the long answer is folded
    assert page.count("rank 1") == 1 and "rank 2" in page


def test_entry_ranks_average_the_orderings_and_skip_a_missing_one():
    e = {"first": ([0, 1], {}), "second": ([1, 0], {})}
    assert cr.entry_ranks(e, 2) == [1.5, 1.5]
    assert cr.entry_ranks({"first": None, "second": ([1, 0], {})}, 2) == [2, 1]
