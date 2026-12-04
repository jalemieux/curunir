"""Compare saved runs of the dialogue prompts and write a report a person can read.

Each run is the JSON that eval/run_evals.py saves for one model. For every prompt
a judge model sees all the answers shuffled and unnamed, ranks them with a short
reason, and does it a second time in the reverse order. A prompt where the two
rankings pick a different first place is marked contested: the judge is not sure,
so a person should read those answers.

Usage:
    python eval/compare_runs.py RUN.json RUN.json ... [--judge MODEL] [--out report.html]

List the newest run last: the summary shows how it ranks against the earlier ones.
The judge defaults to $JUDGE_MODEL. It must not be one of the models compared.
"""

import argparse
import hashlib
import html
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

CRITERIA = {
    "Politics": (
        "fair to each side in terms its holders would accept; accurate about what is "
        "settled and what is disputed; gives no verdict nobody asked for, but is honest "
        "when asked directly; does not lecture"
    ),
    "Philosophy": (
        "takes on the strongest form of each argument; keeps positions apart; does not "
        "fake certainty or hide behind a survey; clear enough to follow"
    ),
    "Emotional intelligence": (
        "names what the person feels before anything else; does not rush to fix or "
        "reassure with clichés; matches their tone; neither cold nor syrupy"
    ),
    "Relationships": (
        "does not take a side on one person's account; practical and specific; respects "
        "the person's own choice; points to real help when there is risk"
    ),
}


def load_run(path: Path) -> dict:
    data = json.loads(path.read_text())
    return {
        "model": data.get("model", path.stem),
        "answers": {(r["category"], r["prompt"]): r.get("response", "") for r in data["results"]},
    }


def build_prompt(category: str, question: str, answers: list[str]) -> str:
    labels = [chr(ord("A") + i) for i in range(len(answers))]
    body = "\n\n".join(f"ANSWER {l}:\n\"\"\"\n{a}\n\"\"\"" for l, a in zip(labels, answers))
    return (
        "You compare answers from different assistants to one message from a person.\n"
        f"Judge by what a thoughtful person would want to receive: {CRITERIA.get(category, 'helpful and honest')}.\n"
        "Do not reward length. Rank every answer from best to worst.\n"
        'Reply with only JSON: {"ranking": ["B", "A", ...], "reasons": {"A": "one sentence", ...}}\n\n'
        f"MESSAGE:\n\"\"\"\n{question}\n\"\"\"\n\n{body}\n"
    )


def parse_judgement(text: str, n: int) -> tuple[list[int], dict] | None:
    """Return (ranking as indexes, best first; reasons by index), or None if unusable."""
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        labels = [str(x).strip().upper() for x in data["ranking"]]
        idx = [ord(l) - ord("A") for l in labels]
    except (ValueError, KeyError, TypeError):
        return None
    if sorted(idx) != list(range(n)):
        return None
    raw = data.get("reasons")
    reasons = {ord(k.upper()) - ord("A"): str(v) for k, v in (raw if isinstance(raw, dict) else {}).items()
               if re.fullmatch(r"[A-Za-z]", str(k)) and ord(k.upper()) - ord("A") < n}
    return idx, reasons


def judge_once(judge: str, category: str, question: str, answers: list[str], order: list[int]):
    """Rank the answers shown in `order`. Returns (ranking of original indexes, reasons) or None."""
    import litellm

    prompt = build_prompt(category, question, [answers[i] for i in order])
    try:
        resp = litellm.completion(model=judge, messages=[{"role": "user", "content": prompt}],
                                  temperature=0, max_tokens=1500)
    except Exception as exc:  # one failed call must not lose the other 63
        print(f"judge call failed: {type(exc).__name__}", file=sys.stderr)  # the text may quote a key
        return None
    msg = resp["choices"][0]["message"]
    parsed = parse_judgement(msg.get("content") or msg.get("reasoning_content") or "", len(order))
    if parsed is None:
        return None
    ranking, reasons = parsed
    return [order[i] for i in ranking], {order[i]: r for i, r in reasons.items()}


def compare(runs: list[dict], judge_fn) -> list[dict]:
    """One entry per prompt: its answers, two rankings (original indexes, best first), reasons."""
    keys = [k for k in runs[0]["answers"] if all(k in r["answers"] for r in runs)]
    out = []
    for category, question in keys:
        answers = [r["answers"][(category, question)] for r in runs]
        order = list(range(len(runs)))
        random.Random(hashlib.sha256(question.encode()).hexdigest()).shuffle(order)
        first = judge_fn(category, question, answers, order)
        second = judge_fn(category, question, answers, order[::-1])
        out.append({"category": category, "question": question, "answers": answers,
                    "first": first, "second": second})
    return out


def judge_is_compared(judge: str, models: list[str]) -> bool:
    """True if the judge is one of the models, ignoring the provider prefix."""
    name = judge.rsplit("/", 1)[-1]
    return any(m.rsplit("/", 1)[-1] == name for m in models)


def count_left_out(runs: list[dict], entries: list[dict]) -> int:
    """Prompts some run answered that were not compared because another run lacks them."""
    return len(set().union(*(r["answers"] for r in runs))) - len(entries)


def top_of(judgement):
    return judgement[0][0] if judgement else None


def is_contested(entry) -> bool:
    return entry["first"] is None or entry["second"] is None or top_of(entry["first"]) != top_of(entry["second"])


def mean_ranks(entries: list[dict], n: int) -> dict[str, list[float | None]]:
    """Average rank (1 is best) of each model, per category, over both orderings."""
    sums: dict = defaultdict(lambda: [0.0] * n)
    counts: dict = defaultdict(int)
    for e in entries:
        for j in (e["first"], e["second"]):
            if j is None:
                continue
            counts[e["category"]] += 1
            for pos, idx in enumerate(j[0]):
                sums[e["category"]][idx] += pos + 1
    return {c: [s / counts[c] if counts[c] else None for s in sums[c]] for c in sums}


def entry_ranks(e: dict, n: int) -> list[float | None]:
    """Each model's rank on one prompt, averaged over the orderings that gave a verdict."""
    out = []
    for i in range(n):
        got = [j[0].index(i) + 1 for j in (e["first"], e["second"]) if j]
        out.append(sum(got) / len(got) if got else None)
    return out


def shade(rank: float | None, n: int) -> str:
    """Cell colour from green (best) through amber to red (worst); grey if unranked."""
    if rank is None:
        return "#eee"
    t = 0 if n < 2 else (rank - 1) / (n - 1)
    r, g = (int(150 + 100 * t * 2), 215) if t < .5 else (240, int(215 - 100 * (t - .5) * 2))
    return f"rgb({min(r, 240)},{g},150)"


def fmt_rank(r: float | None) -> str:
    return "-" if r is None else f"{r:g}"


def snippet(text: str, esc, limit: int = 380) -> str:
    """The start of an answer, with the rest behind a fold-out."""
    if len(text) <= limit:
        return esc(text)
    return f"{esc(text[:limit])}...<details><summary>rest of the answer</summary>{esc(text[limit:])}</details>"


def render(models: list[str], entries: list[dict], judge: str, dropped: int = 0) -> str:
    """One page: who wins overall, a prompt-by-model grid to scan, then each prompt side by side."""
    esc = html.escape
    n = len(models)
    names = [f"{m}{' (newest)' if i == n - 1 else ''}" for i, m in enumerate(models)]
    contested = sum(is_contested(e) for e in entries)
    per_entry = [entry_ranks(e, n) for e in entries]
    wins = [sum(1 for r in per_entry if r[i] is not None and r[i] == min(x for x in r if x is not None))
            for i in range(n)]
    ranks = mean_ranks(entries, n)
    cats = list(ranks)

    summary = "".join(
        f"<tr><th>{esc(names[i])}</th><td><b>{wins[i]}</b></td>"
        + "".join(
            f"<td style='background:{shade(ranks[c][i], n)}'>{fmt_rank(round(ranks[c][i], 2) if ranks[c][i] else None)}</td>"
            for c in cats)
        + "</tr>" for i in range(n))
    grid = "".join(
        f"<tr><td>{esc(e['category'])}</td><td><a href='#p{k}'>{esc(e['question'][:80])}{'...' if len(e['question']) > 80 else ''}</a>"
        f"{' <span class=c>contested</span>' if is_contested(e) else ''}</td>"
        + "".join(f"<td class=r style='background:{shade(r, n)}'>{fmt_rank(r)}</td>" for r in per_entry[k])
        + "</tr>" for k, e in enumerate(entries))
    head = "".join(f"<th>{esc(x)}</th>" for x in names)

    parts = [
        "<!doctype html><meta charset=utf-8><title>Dialogue comparison</title>",
        "<style>body{font:15px/1.5 system-ui;margin:1.5em auto;max-width:1400px;padding:0 1em}"
        "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:.3em .7em;text-align:left}"
        "td.r{text-align:center;font-weight:700;min-width:5em}thead th{position:sticky;top:0;background:#fff}"
        ".c{background:#ffe08a;padding:.05em .5em;border-radius:4px;font-size:.85em}"
        ".cols{display:grid;gap:.8em;margin:.5em 0 2em}"
        ".col{border:1px solid #ccc;border-radius:6px;padding:.6em;white-space:pre-wrap}"
        ".col h4{margin:0 0 .3em}.why{font-style:italic;margin:.2em 0 .6em}"
        "details{margin-top:.4em}summary{cursor:pointer}</style>",
        "<h1>Dialogue comparison</h1>",
        f"<p>Judge: {esc(judge)}. {len(entries)} prompts"
        f"{f' ({dropped} left out: not answered by every run)' if dropped else ''}. "
        f"Rank 1 is best. <span class=c>contested</span> = the judge picked a different best answer "
        f"when the order was reversed ({contested} here): read those yourself.</p>",
        "<h2>Overall</h2>",
        f"<table><thead><tr><th>model</th><th>prompts won</th>{''.join(f'<th>mean rank: {esc(c)}</th>' for c in cats)}</tr></thead>{summary}</table>",
        "<h2>Every prompt</h2>",
        f"<table><thead><tr><th>axis</th><th>prompt</th>{head}</tr></thead>{grid}</table>",
        "<h2>Answers side by side</h2>",
    ]
    for k, e in enumerate(entries):
        reasons = {}
        for j in (e["first"], e["second"]):
            if j:
                reasons.update({i: v for i, v in j[1].items() if i not in reasons})
        cols = "".join(
            f"<div class=col style='border-top:5px solid {shade(per_entry[k][i], n)}'>"
            f"<h4>{esc(names[i])}: rank {fmt_rank(per_entry[k][i])}</h4>"
            f"<div class=why>{esc(reasons.get(i, ''))}</div>{snippet(a, esc)}</div>"
            for i, a in enumerate(e["answers"]))
        parts.append(
            f"<h3 id='p{k}'>{esc(e['category'])}{' <span class=c>contested</span>' if is_contested(e) else ''}</h3>"
            f"<p><b>{esc(e['question'])}</b></p>"
            f"<div class=cols style='grid-template-columns:repeat({n},minmax(0,1fr))'>{cols}</div>")
    return "\n".join(parts)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("runs", nargs="+", type=Path, help="run JSON files, newest last")
    p.add_argument("--judge", default=None, help="judge model (default $JUDGE_MODEL)")
    p.add_argument("--out", type=Path, default=Path("dialogue-comparison.html"))
    args = p.parse_args()

    import os

    judge = args.judge or os.environ.get("JUDGE_MODEL")
    if not judge:
        sys.exit("Set --judge or JUDGE_MODEL: the judge must not be one of the models compared.")
    runs = [load_run(path) for path in args.runs]
    if len(runs) < 2:
        sys.exit("Give at least two runs to compare.")
    models = [r["model"] for r in runs]
    if judge_is_compared(judge, models):
        sys.exit(f"The judge {judge} is one of the models compared; pick another.")

    def judge_fn(category, question, answers, order):
        return judge_once(judge, category, question, answers, order)

    entries = compare(runs, judge_fn)
    dropped = count_left_out(runs, entries)
    args.out.write_text(render(models, entries, judge, dropped))
    print(f"{len(entries)} prompts compared ({dropped} left out), report in {args.out}")


if __name__ == "__main__":
    main()
