"""Compare saved runs of the dialogue prompts and write a report a person can read.

Each run is the JSON that eval/run_evals.py saves for one model. For every prompt
a judge model sees all the answers shuffled and unnamed, ranks them with a short
reason, and does it a second time in the reverse order. A prompt where the two
rankings pick a different first place is marked contested: the judge is not sure,
so a person should read those answers.

Usage:
    python eval/compare_runs.py RUN.json RUN.json ... [--judge MODEL] [--out report.html]

List any number of runs, one per model. The report ranks every model on each axis.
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


def ordinal(n: int) -> str:
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(n, f"{n}th")


def rank_label(e: dict, i: int, n: int) -> str:
    """One model's rank on one prompt: '1st of 4', or '1st or 2nd of 4' when the orderings differ."""
    got = sorted({j[0].index(i) + 1 for j in (e["first"], e["second"]) if j})
    if not got:
        return "not ranked"
    return " or ".join(ordinal(r) for r in (got if len(got) == 1 else [got[0], got[-1]])) + f" of {n}"


def axis_order(means: dict, cat: str) -> list[tuple[int, bool, int]]:
    """(place, tied, model index) for one axis, best first. Tied models share a place."""
    vals = means[cat]
    order = sorted(range(len(vals)), key=lambda i: (vals[i] is None, vals[i] or 0))
    out, place = [], 0
    for k, i in enumerate(order):
        if k == 0 or vals[i] != vals[order[k - 1]]:
            place = k + 1
        out.append((place, sum(1 for v in vals if v is not None and v == vals[i]) > 1, i))
    return out


def prompts_won(entries: list[dict], n: int, cat: str | None = None) -> list[int]:
    """Prompts where each model ranked first. A tie for first counts for each tied model."""
    wins = [0] * n
    for e in entries:
        if cat is not None and e["category"] != cat:
            continue
        r = entry_ranks(e, n)
        best = [x for x in r if x is not None]
        for i in range(n):
            if r[i] is not None and r[i] == min(best):
                wins[i] += 1
    return wins


def join_names(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


REPORT_CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1a1a1f;--muted:#5f6672;--bd:#d1d5db;--panel:#f4f4f8;--ac:#4f46e5;--acs:#eef0ff;--warn:#713f12;--warnbg:#fef3c7}
@media (prefers-color-scheme:dark){:root{--bg:#0a0a12;--fg:#e0e0e0;--muted:#9a9aa8;--bd:#2a2a3e;--panel:#12121c;--ac:#8b85f5;--acs:#1a1a2e;--warn:#facc15;--warnbg:#2a2110}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:1rem/1.55 system-ui,sans-serif}
.wrap{max-width:90rem;margin:0 auto;padding:1rem 1.25rem 3rem}
h1{font-size:1.5rem;margin:.5rem 0}h2{font-size:1.15rem;margin:2rem 0 .5rem}h3{font-size:1rem;margin:0}
.muted{color:var(--muted)}.big{font-size:1.15rem;font-weight:600;margin:.25rem 0}
.box{border:1px solid var(--bd);border-radius:.75rem;padding:1rem;background:var(--panel)}
.head{margin:0 0 .5rem;font-size:.92rem;color:var(--muted)}.head b{color:var(--fg)}
.chip{display:inline-block;border-radius:999px;padding:.05rem .6rem;font-size:.85rem;font-weight:600;white-space:nowrap}
.warn{background:var(--warnbg);color:var(--warn)}
.ax{padding:.7rem 0;border-top:1px solid var(--bd)}.ax:first-of-type{border-top:0}
.sent{margin:0 0 .4rem;font-size:1.05rem}
.ord,.more ol{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:.4rem}
.ord li,.more li{border:1px solid var(--bd);border-radius:.5rem;padding:.1rem .6rem;background:var(--bg)}
.ord li.first{border-color:var(--ac);background:var(--acs);font-weight:700}
.pos,.avg{color:var(--muted);font-weight:400}.avg{margin-left:.2rem}
.more{margin-top:.4rem}.more:not([open]) .mc,.more[open] .mo{display:none}
.more summary{cursor:pointer;min-height:2.5rem;display:inline-flex;align-items:center;color:var(--ac)}
.ctl{display:flex;flex-wrap:wrap;gap:.75rem;align-items:flex-end;margin:1rem 0}.mods[open]{flex-basis:100%}
.seg{display:flex;flex-wrap:wrap;gap:.4rem;align-items:center}.seg .lg{font-size:.85rem;color:var(--muted);width:0;min-width:100%;white-space:nowrap}
.seg a{border:1px solid var(--bd);border-radius:.5rem;padding:.5rem .8rem;color:var(--fg);text-decoration:none;min-height:2.5rem;display:inline-flex;align-items:center}
.seg a:focus-visible,.more summary:focus-visible,.ctl input:focus-visible,a:focus-visible{outline:2px solid var(--ac);outline-offset:2px}
fieldset{border:1px solid var(--bd);border-radius:.75rem;padding:.4rem .8rem .6rem;margin:0}legend{font-size:.85rem;color:var(--muted);padding:0 .3rem}
.ctl label{display:inline-flex;gap:.4rem;align-items:center;min-height:2.5rem;margin-right:.8rem;cursor:pointer}
.ctl input{width:1.1rem;height:1.1rem}
.pw{margin:0;padding-left:1.2rem}
.showing span{display:none}.showing{font-weight:600}
.rows{margin:.6rem 0 0}
.row{display:grid;grid-template-columns:11rem minmax(0,1fr);gap:1rem;border-top:1px solid var(--bd);padding:.75rem 0}.row:first-child{border-top:0}
.row{border-left:3px solid transparent;padding-left:.75rem}.row.top{border-left-color:var(--ac)}
.row .nm{font-weight:700;overflow-wrap:anywhere}.row .full{color:var(--muted);font-size:.75rem;overflow-wrap:anywhere}.row .rk{color:var(--muted);font-size:.85rem}
.clamp{max-height:8.5rem;overflow:hidden;position:relative}.clamp::after{content:"";position:absolute;left:0;right:0;bottom:0;height:2.2rem;background:linear-gradient(transparent,var(--bg))}
.cl:checked~.clamp{max-height:none}.cl:checked~.clamp::after{display:none}
.tog{display:inline-block;margin-top:.25rem;color:var(--ac);cursor:pointer;font-size:.9rem}.tog .fewer,.cl:checked~.tog .full-ans{display:none}.cl:checked~.tog .fewer{display:inline}
.cl{position:absolute;opacity:0;pointer-events:none}.cl:focus-visible~.tog{outline:2px solid var(--ac);outline-offset:2px}
.bar{display:flex;flex-wrap:wrap;gap:.5rem 1rem;align-items:center;margin:.5rem 0}
.mods summary{cursor:pointer;color:var(--ac);border:1px solid var(--bd);border-radius:.5rem;padding:.5rem .8rem;min-height:2.5rem;display:inline-flex;align-items:center}
.mods summary:focus-visible{outline:2px solid var(--ac);outline-offset:2px}
.links a{margin-right:1rem;color:var(--ac)}
@media (max-width:40rem){.row{grid-template-columns:1fr;gap:.3rem}}
.why{margin:.4rem 0;font-weight:500}.why .lb{color:var(--muted);font-weight:400;font-size:.85rem}.ans{margin:.4rem 0 0;overflow-wrap:anywhere}.ans p{margin:.4rem 0}.ans h4{margin:.7rem 0 .2rem;font-size:1rem}.ans ul,.ans ol{margin:.3rem 0;padding-left:1.2rem}.ans code{background:var(--panel);border-radius:.25rem;padding:0 .25rem}
.card{border:1px solid var(--bd);border-radius:.75rem;padding:1rem;margin:1rem 0}
.how{font-size:.9rem;color:var(--muted);margin:.5rem 0}
.anc{display:block;height:0}
@media (prefers-reduced-motion:no-preference){html{scroll-behavior:smooth}}
"""


def short_names(models: list[str]) -> list[str]:
    """What tells the models apart, without the router prefix: `openrouter/anthropic/claude-x`
    shows as `claude-x`. Two models that end alike keep their vendor as well."""
    parts = [[p for p in m.split("/") if p and p != "openrouter"] or [m] for m in models]
    last = [p[-1] for p in parts]
    return [("/".join(p[-2:]) if last.count(last[i]) > 1 else last[i]) for i, p in enumerate(parts)]


_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITAL = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")
_CODE = re.compile(r"`([^`\n]+)`")
_LIST = re.compile(r"^\s*(?:([-*+])|(\d+)[.)])\s+(.*)$")


def md_html(text: str) -> str:
    """The few Markdown forms a model uses in an answer (headings, bold, italic, code, lists,
    paragraphs) as HTML, so the models are compared on what they say and not on their symbols.
    Everything is escaped first and the tags are only the ones made here, so a hostile answer
    cannot add markup."""
    def inline(t: str) -> str:
        t = html.escape(t)
        t = _CODE.sub(r"<code>\1</code>", t)
        t = _BOLD.sub(r"<b>\1</b>", t)
        return _ITAL.sub(r"<i>\1</i>", t)

    out: list[str] = []
    para: list[str] = []
    items: list[str] = []
    kind = ""

    def flush_para():
        if para:
            out.append("<p>" + "<br>".join(inline(x) for x in para) + "</p>")
            para.clear()

    def flush_list():
        nonlocal kind
        if items:
            out.append(f"<{kind}>" + "".join(f"<li>{inline(x)}</li>" for x in items) + f"</{kind}>")
            items.clear()
        kind = ""

    for line in text.splitlines():
        if not line.strip():
            flush_para(); flush_list()
            continue
        h = re.match(r"^\s*#{1,6}\s+(.*?)\s*#*\s*$", line)
        m = _LIST.match(line)
        if h:
            flush_para(); flush_list()
            out.append(f"<h4>{inline(h.group(1))}</h4>")
        elif m:
            flush_para()
            want = "ul" if m.group(1) else "ol"
            if kind and kind != want:
                flush_list()
            kind = want
            items.append(m.group(3))
        else:
            flush_list()
            para.append(line.strip())
    flush_para(); flush_list()
    return "".join(out)


def render(models: list[str], entries: list[dict], judge: str, dropped: int = 0) -> str:
    """One page, no scripts. Who is best on each axis, filters for the axis and the models,
    the contested prompts to read first, then every prompt with every answer side by side.

    Every string from a run (model names, categories, questions, answers, reasons) goes through
    html.escape. Only numbers reach style or attribute values: axes and models are addressed
    by index, never by name.
    """
    esc = html.escape
    n = len(models)
    full_names = models
    models = short_names(models)  # what a reader sees; the full ids stay in the answer headers
    cats = list(dict.fromkeys(e["category"] for e in entries))
    means = {c: v for c, v in mean_ranks(entries, n).items()}
    for c in cats:
        means.setdefault(c, [None] * n)  # every judge call on this axis failed
    axis_no = {c: k for k, c in enumerate(cats)}
    counts = {c: sum(1 for e in entries if e["category"] == c) for c in cats}
    per_entry = [entry_ranks(e, n) for e in entries]
    contested = [k for k, e in enumerate(entries) if is_contested(e)]

    def sentence(c: str) -> str:
        order = axis_order(means, c)
        k = counts[c]
        if all(v is None for v in means[c]):
            return f"<b>{esc(c)}:</b> no usable judgement."
        best = [i for p, t, i in order if p == 1]
        wins = prompts_won(entries, n, c)
        won = [wins[i] for i in best]
        names = join_names([esc(models[i]) for i in best])
        s = f"<b>{esc(c)}:</b> {names} {'tied for best' if len(best) > 1 else 'best'}, "
        if len(best) == 1:
            s += f"won {won[0]} of {k} prompt{'s' if k != 1 else ''}. "
        elif len(set(won)) == 1:
            s += f"each won {won[0]} of {k} prompt{'s' if k != 1 else ''}. "
        else:
            s += f"won {join_names([str(w) for w in won])} of {k} prompts. "
        last_place = max(p for p, t, i in order)
        last = [esc(models[i]) for p, t, i in order if p == last_place]
        if len(last) < n:
            s += f"{join_names(last)} {'tied for last' if len(last) > 1 else 'last'}."
        return s

    def chip(p: int, tied: bool, i: int, c: str) -> str:
        v = means[c][i]
        score = "-" if v is None else f"{v:.1f}"
        return (f"<li{' class=first' if p == 1 else ''}><span class=pos>{'=' if tied else ''}{p}.</span> "
                f"{esc(models[i])} <span class=avg>{score}</span></li>")

    cap = 3 if n > 4 else n
    axis_html = ""
    for c in cats:
        if all(v is None for v in means[c]):
            axis_html += f"<div class=ax><p class=sent>{sentence(c)}</p></div>"
            continue
        order = axis_order(means, c)
        rest = order[cap:]
        more = (f"<details class=more><summary><span class=mo>Show {len(rest)} more</span><span class=mc>Show fewer</span></summary><ol start={cap + 1}>"
                f"{''.join(chip(p, t, i, c) for p, t, i in rest)}</ol></details>") if rest else ""
        axis_html += (f"<div class=ax><p class=sent>{sentence(c)}</p>"
                      f"<ol class=ord>{''.join(chip(p, t, i, c) for p, t, i in order[:cap])}</ol>{more}</div>")

    # Filters without scripts: the axis is the address fragment (:target); the models are checkboxes.
    css = f"body:not(:has(.anc:target)) .card:not(.x0){{display:none}}"
    css += ("body:not(:has(.anc:target)) .seg a[href='#a0']{background:var(--acs);border-color:var(--ac);font-weight:600}"
            "body:not(:has(.anc:target)) .showing .s0{display:inline}")
    for k in range(len(cats)):
        css += (f"body:has(#a{k}:target) .card:not(.x{k}){{display:none}}"
                f"body:has(#a{k}:target) .seg a[href='#a{k}']{{background:var(--acs);border-color:var(--ac);font-weight:600}}"
                f"body:has(#a{k}:target) .showing .s{k}{{display:inline}}")
    css += ("body:has(#all:target) .showing .sall{display:inline}"
            "body:has(#all:target) .seg a[href='#all']{background:var(--acs);border-color:var(--ac);font-weight:600}")
    css += "".join(f"body:has(#m{i}:not(:checked)) .m{i}{{display:none}}" for i in range(n))

    seg = "".join(f"<a href='#a{k}'>{esc(c)}</a>" for c, k in axis_no.items()) + "<a href='#all'>All axes</a>"
    boxes = "".join(f"<label><input type=checkbox id=m{i} checked> {esc(m)}</label>" for i, m in enumerate(models))
    def plural(k: int) -> str:
        return f"{k} prompt{'s' if k != 1 else ''}"

    showing = "".join(f"<span class=s{k}>{esc(c)}: {plural(counts[c])}</span>" for c, k in axis_no.items())
    showing += f"<span class=sall>All axes: {plural(len(entries))}</span>"
    anchors = "<span class=anc id=all></span>" + "".join(f"<span class=anc id=a{k}></span>" for k in range(len(cats)))

    def best_line(k: int) -> str:
        e = entries[k]
        tops = {top_of(j) for j in (e["first"], e["second"]) if j}
        if len(tops) == 1:
            return f"Best: {esc(models[tops.pop()])}"
        return "Split: " + " or ".join(esc(models[t]) for t in sorted(tops)) if tops else "No usable ranking"

    CONT = "<span class='chip warn'>Contested</span>"
    read_first = "".join(
        f"<li><a href='#a{axis_no[entries[k]['category']]}'>{esc(entries[k]['category'])}</a>: "
        f"{esc(entries[k]['question'])} <span class=muted>{best_line(k)}</span></li>"
        for k in contested) or "<li>None.</li>"
    won_all = prompts_won(entries, n)
    pw = "".join(f"<li><b>{esc(m)}</b>: won {won_all[i]} of {len(entries)} prompts</li>" for i, m in enumerate(models))

    cards = ""
    for k in sorted(range(len(entries)), key=lambda k: (k not in contested, k)):
        e = entries[k]
        reasons: dict = {}
        for j in (e["first"], e["second"]):
            if j:
                reasons.update({i: v for i, v in j[1].items() if i not in reasons})
        by_rank = sorted(range(n), key=lambda i: (per_entry[k][i] is None, per_entry[k][i] or 0))
        def row(k: int, i: int) -> str:
            ans = str(e["answers"][i])
            long = len(ans) > 700 or ans.count("\n") > 8  # no script, so a guess: long ones stop after about six lines
            body = (f"<input type=checkbox class=cl id=f{k}_{i} aria-label='Show the full answer'>"
                    f"<div class='ans clamp'>{md_html(ans)}</div>"
                    f"<label class=tog for=f{k}_{i}><span class=full-ans>Show full answer</span><span class=fewer>Show less</span></label>"
                    if long else f"<div class=ans>{md_html(ans)}</div>")
            why = f"<div class=why><span class=lb>Judge: </span>{esc(reasons[i])}</div>" if reasons.get(i) else ""
            return (f"<div class='row m{i}{' top' if per_entry[k][i] == 1 else ''}'><div><div class=nm>{esc(models[i])}</div>"
                    f"<div class=full>{esc(full_names[i])}</div><div class=rk>{rank_label(e, i, n)}</div></div>"
                    f"<div>{why}{body}</div></div>")

        rows = "".join(row(k, i) for i in by_rank)
        cards += (f"<section class='card x{axis_no[e['category']]}'><div class=muted>{esc(e['category'])}"
                  f"{' ' + CONT if k in contested else ''}</div><h3>{esc(e['question'])}</h3>"
                  f"<div class=big>{best_line(k)}</div><div class=rows>{rows}</div></section>")

    left_out = f" ({dropped} left out: not answered by every run)" if dropped else ""
    return (
        f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>Dialogue comparison</title><style>{REPORT_CSS}{css}</style><div class=wrap>"
        f"<h1>Dialogue comparison</h1><p class=muted>Judge: {esc(judge)}. {len(entries)} prompts compared{left_out}, {n} models.</p>"
        f"<div class=ctl><div class=seg role=group aria-label='Show prompts from'><span class=lg>Show prompts from</span>{seg}</div>"
        f"<details class=mods><summary>Models ({n})</summary><fieldset><legend>Show answers from</legend>{boxes}</fieldset></details></div>"
        f"<p class='links'><a href='#sec-best'>Who is best</a><a href='#sec-contested'>Contested prompts</a>"
        f"<a href='#sec-won'>Prompts won</a></p>"
        f"{anchors}<p class=showing aria-live=polite>Showing: {showing}</p>"
        f"<p class=how>Best answer first within each prompt. The page opens on the first axis; "
        f"use “Show prompts from” to change it.</p>{cards}"
        f"<h2 id=sec-best>Who is best, axis by axis</h2><div class=box><p class=head>Number next to a name: average rank out of {n} "
        f"models. <b>Lower is better</b>: 1.0 means first on every prompt.</p>{axis_html}</div>"
        f"<h2 id=sec-contested>Read these first: contested prompts</h2><ul>{read_first}</ul>"
        f"<p class=how><b>How to read ranks.</b> The judge ranks every prompt twice, with the answers in opposite orders, "
        f"to cancel the bias of reading one first. When both rankings agree you see one rank (“1st of {n}”). "
        f"When they disagree you see both (“1st or 2nd of {n}”) and the prompt is marked {CONT}. "
        f"An average like 2.5 is an average of ranks, not an error. Tied models share a number (“=1.”).</p>"
        f"<h2 id=sec-won>Prompts won (a tie counts for each tied model)</h2><ul class=pw>{pw}</ul></div></html>"
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("runs", nargs="+", type=Path, help="run JSON files, one per model")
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
