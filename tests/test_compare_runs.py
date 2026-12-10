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
    assert "Contested" in page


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


def _entries(n=3):
    """Two prompts on two axes for n models: model 0 is best on Politics; on Relationships the two orderings are opposite, so every model ties."""
    return [
        {"category": "Politics", "question": "q1", "answers": [f"a{i}" for i in range(n)],
         "first": (list(range(n)), {0: "why0"}), "second": (list(range(n)), {})},
        {"category": "Relationships", "question": "q2", "answers": [f"b{i}" for i in range(n)],
         "first": (list(range(n))[::-1], {}), "second": (list(range(n)), {})},
    ]


def test_report_says_who_is_best_on_each_axis_in_a_sentence():
    page = cr.render(["m0", "m1", "m2"], _entries(), "j")
    assert "<b>Politics:</b> m0 best, won 1 of 1 prompt. m2 last." in page
    assert "Lower is better" in page and "out of 3 models" in page


def test_tied_models_share_a_place_and_the_sentence_says_tied():
    page = cr.render(["m0", "m1", "m2"], _entries(), "j")
    assert "<b>Relationships:</b> m0, m1 and m2 tied for best" in page
    assert "=1.</span> m0" in page and "=1.</span> m2" in page
    assert "tied for last" not in page


def test_each_card_says_its_rank_of_n_and_both_when_the_orderings_differ():
    page = cr.render(["m0", "m1", "m2"], _entries(), "j")
    assert "1st of 3" in page and "1st or 3rd of 3" in page


def test_prompts_won_counts_a_tie_for_each_model_and_says_so():
    page = cr.render(["m0", "m1", "m2"], _entries(), "j")
    assert "a tie counts for each tied model" in page
    assert "<b>m0</b>: won 2 of 2 prompts" in page and "<b>m2</b>: won 1 of 2 prompts" in page


def test_contested_prompts_link_to_their_axis_and_come_first_in_the_cards():
    page = cr.render(["m0", "m1", "m2"], _entries(), "j")
    assert "<a href='#a1'>Relationships</a>: q2" in page
    assert page.index("<h3>q2</h3>") < page.index("<h3>q1</h3>")


def test_the_page_opens_on_the_first_axis_and_filters_need_no_script():
    page = cr.render(["m0", "m1", "m2"], _entries(), "j")
    assert "<script" not in page
    assert "body:not(:has(.anc:target)) .card:not(.x0){display:none}" in page
    assert "id=m1 checked" in page and ".m1{display:none}" in page
    assert "<details class=mods><summary>Models (3)</summary>" in page  # the model list folds away


def test_more_than_four_models_show_the_top_three_and_the_rest_behind_a_control():
    page = cr.render([f"m{i}" for i in range(6)], _entries(6), "j")
    assert "Show 3 more" in page and "Show fewer" in page
    assert "more</summary>" not in cr.render(["m0", "m1", "m2"], _entries(), "j")


def test_an_axis_where_every_judge_call_failed_says_so_and_does_not_crash():
    entries = _entries()
    entries[1]["first"] = entries[1]["second"] = None
    page = cr.render(["m0", "m1", "m2"], entries, "j")
    assert "<b>Relationships:</b> no usable judgement." in page
    assert "<b>Politics:</b> m0 best" in page and "href='#a1'" in page
    assert page.count("<ol class=ord>") == 1


def test_a_tie_for_best_gives_each_models_win_count():
    entries = [
        {"category": "Politics", "question": "q1", "answers": ["a", "b", "c"],
         "first": ([0, 1, 2], {}), "second": ([0, 1, 2], {})},
        {"category": "Politics", "question": "q2", "answers": ["a", "b", "c"],
         "first": ([1, 0, 2], {}), "second": ([1, 0, 2], {})},
    ]
    page = cr.render(["m0", "m1", "m2"], entries, "j")
    assert "m0 and m1 tied for best, each won 1 of 2 prompts." in page


def test_the_showing_line_says_prompt_for_one_and_prompts_for_more():
    page = cr.render(["m0", "m1", "m2"], _entries(), "j")
    assert "Politics: 1 prompt<" in page and "All axes: 2 prompts<" in page


def test_report_addresses_axes_and_models_by_number_never_by_name():
    entries = _entries()
    entries[0]["category"] = "x</style><b onload=1>"
    page = cr.render(["<i>", "m1", "m2"], entries, "j")
    assert "<i>" not in page and "&lt;i&gt;" in page
    assert "</style><b" not in page.split("</style>", 1)[1].split("<div class=wrap>")[0]
    assert "x</style><b onload=1>" not in page


def test_entry_ranks_average_the_orderings_and_skip_a_missing_one():
    e = {"first": ([0, 1], {}), "second": ([1, 0], {})}
    assert cr.entry_ranks(e, 2) == [1.5, 1.5]
    assert cr.entry_ranks({"first": None, "second": ([1, 0], {})}, 2) == [2, 1]


def test_markdown_in_an_answer_reads_as_text_not_symbols():
    out = cr.md_html("## Your case:\n\n**U.S. minimum wage** is *a floor*.\n- one\n- two\n\n1. first\n2. second\nplain `code`")
    assert "<h4>Your case:</h4>" in out
    assert "<b>U.S. minimum wage</b>" in out and "<i>a floor</i>" in out
    assert "<ul><li>one</li><li>two</li></ul>" in out and "<ol><li>first</li><li>second</li></ol>" in out
    assert "<code>code</code>" in out
    assert "**" not in out and "##" not in out


def test_markdown_cannot_add_markup():
    out = cr.md_html('**<script>alert(1)</script>** <img src=x onerror=y> [a](javascript:z)')
    assert "<script" not in out and "<img" not in out
    assert "&lt;script&gt;" in out


def test_model_names_drop_the_router_prefix_and_keep_the_vendor_only_for_a_clash():
    names = cr.short_names(["openrouter/anthropic/claude-opus-4.1", "openrouter/moonshotai/kimi-k2", "plain"])
    assert names == ["claude-opus-4.1", "kimi-k2", "plain"]
    clash = cr.short_names(["openrouter/a/m", "openrouter/b/m"])
    assert clash == ["a/m", "b/m"]


def test_the_page_shows_short_names_with_the_full_id_and_gives_each_model_a_row():
    models = [f"openrouter/v{i}/model-{i}" for i in range(7)]
    entries = [{"category": "Politics", "question": "q", "answers": [f"**a{i}**" for i in range(7)],
                "first": ([0, 1, 2, 3, 4, 5, 6], {}), "second": ([0, 1, 2, 3, 4, 5, 6], {})}]
    page = cr.render(models, entries, "judge")
    assert "<div class=nm>model-3</div>" in page and "<div class=full>openrouter/v3/model-3</div>" in page
    assert page.count("<div class='row m") == 7 and "grid-auto-flow" not in page  # one row per model
    assert "<b>a3</b>" in page and "**a3**" not in page


def test_the_filters_and_the_answers_come_before_the_summaries():
    models = ["m0", "m1", "m2"]
    page = cr.render(models, _entries(), "j")
    assert page.index("Show prompts from") < page.index("<section class='card") < page.index("Who is best, axis by axis")
    assert page.index("<section class='card") < page.index("Prompts won (a tie")
    assert "href='#sec-best'" in page and "id=sec-best" in page


def test_a_long_answer_stops_after_a_few_lines_with_a_control_and_a_short_one_does_not():
    entries = [{"category": "Politics", "question": "q", "answers": ["short", "long " * 300],
                "first": ([0, 1], {}), "second": ([0, 1], {})}]
    page = cr.render(["m0", "m1"], entries, "j")
    assert page.count("Show full answer") == 1
    assert page.count("class=tog") == 1 and page.count("class='ans clamp'") == 1


def test_the_command_writes_the_report(tmp_path, monkeypatch, capsys):
    """`python eval/compare_runs.py a.json b.json --judge j --out f` (the README's command) writes the page."""
    for name in ("a", "b"):
        (tmp_path / f"{name}.json").write_text(json.dumps(
            {"model": f"model-{name}", "results": [{"category": "Politics", "prompt": "q", "response": f"**{name}**"}]}))
    out = tmp_path / "report.html"
    monkeypatch.setattr(cr, "judge_once", lambda judge, category, question, answers, order: (list(order), {}))
    monkeypatch.setattr("sys.argv", ["compare_runs.py", str(tmp_path / "a.json"), str(tmp_path / "b.json"),
                                     "--judge", "some-judge", "--out", str(out)])
    cr.main()
    page = out.read_text()
    assert "<b>a</b>" in page and "model-b" in page and "1 prompts compared" in capsys.readouterr().out


def test_the_judges_reason_is_labelled_and_an_empty_one_leaves_no_box():
    page = cr.render(["m0", "m1"], _entries(2), "j")
    assert "<div class=why><span class=lb>Judge: </span>why0</div>" in page
    assert page.count("class=why") == 1  # only model 0 has a reason on the first prompt
