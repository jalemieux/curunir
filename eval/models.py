"""Pick models from OpenRouter's public list and save them for `python -m eval run`.

    python -m eval models claude opus                 # search by words in the id or name
    python -m eval models --tools --vision --max-price 5
    python -m eval models glm --pick 1,3 --save       # keep numbers 1 and 3 in the saved list

The list needs no key. Names come from outside, so control characters are removed before printing.
"""

import re
import sys
import unicodedata
from pathlib import Path

import httpx

URL = "https://openrouter.ai/api/v1/models"
SAVED = Path(__file__).parent / "model_sweep_models.txt"
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SAFE_ID = re.compile(r"[A-Za-z0-9._:/+-]+")


def fetch(url: str = URL) -> list[dict]:
    resp = httpx.get(url, timeout=30)
    resp.raise_for_status()
    return resp.json()["data"]


def clean(text) -> str:
    """Drop control characters and invisible format characters (such as a right-to-left override)."""
    return "".join(c for c in _CONTROL.sub("", str(text)) if unicodedata.category(c) != "Cf")


def per_million(price) -> float | None:
    """USD per million tokens from OpenRouter's per-token price string."""
    try:
        return float(price) * 1_000_000
    except (TypeError, ValueError):
        return None


def describe(m: dict) -> dict:
    pricing = m.get("pricing") or {}
    return {
        "id": clean(m.get("id", "")),
        "name": clean(m.get("name", "")),
        "context": int(m.get("context_length") or 0),
        "in": per_million(pricing.get("prompt")),
        "out": per_million(pricing.get("completion")),
        "tools": "tools" in (m.get("supported_parameters") or []),
        "vision": "image" in ((m.get("architecture") or {}).get("input_modalities") or []),
    }


def select(models: list[dict], words: list[str], *, tools=False, vision=False,
           min_context: int = 0, max_price: float | None = None) -> list[dict]:
    """Models whose id or name holds every word and that pass the filters, by provider then id."""
    out = []
    for m in map(describe, models):
        text = f"{m['id']} {m['name']}".lower()
        if not all(w.lower() in text for w in words):
            continue
        if (tools and not m["tools"]) or (vision and not m["vision"]) or m["context"] < min_context:
            continue
        if max_price is not None and (m["in"] is None or m["in"] > max_price):
            continue
        out.append(m)
    return sorted(out, key=lambda m: (m["id"].split("/")[0], m["id"]))


def table(rows: list[dict]) -> str:
    def price(p):
        return "?" if p is None else ("free" if p == 0 else f"{p:g}")

    lines = [f"{'#':>3}  {'model id':<46}{'context':>9}  {'$/M in':>8}{'$/M out':>9}  tools vision"]
    for i, m in enumerate(rows, 1):
        lines.append(f"{i:>3}  {m['id']:<46}{m['context']:>9}  {price(m['in']):>8}{price(m['out']):>9}  "
                     f"{'yes' if m['tools'] else '-':<5} {'yes' if m['vision'] else '-'}")
    return "\n".join(lines)


def parse_pick(text: str, count: int) -> list[int]:
    """'1,3,5-6' as indexes into a list of `count`; raises ValueError on a bad entry."""
    picked = []
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        a, _, b = part.partition("-")
        lo, hi = int(a), int(b or a)
        if not 1 <= lo <= hi <= count:
            raise ValueError(f"{part} is outside 1-{count}")
        picked.extend(range(lo - 1, hi))
    return list(dict.fromkeys(picked))


def save(ids: list[str], path: Path | None = None) -> None:
    """Replace the model lines in the saved file; its comment header stays."""
    path = path or SAVED
    bad = [i for i in ids if not _SAFE_ID.fullmatch(i)]
    if bad:  # `run` reads this file as `id [provider]` with # comments, and @ splits a provider off
        raise ValueError(f"cannot save {clean(bad[0])!r}: an id may hold only letters, digits and . _ : / + -")
    keep = [ln for ln in path.read_text().splitlines() if ln.strip().startswith("#") or not ln.strip()] \
        if path.exists() else []
    while keep and not keep[-1].strip():
        keep.pop()
    path.write_text("\n".join(keep + [""] + [f"openrouter/{i}" for i in ids]) + "\n")


def run(args, models: list[dict] | None = None) -> int:
    try:
        models = fetch() if models is None else models
    except (httpx.HTTPError, KeyError, ValueError) as e:
        print(f"Could not read OpenRouter's model list: {type(e).__name__}")
        return 1
    rows = select(models, args.words, tools=args.tools, vision=args.vision,
                  min_context=args.min_context, max_price=args.max_price)
    if not rows:
        print("No models match.")
        return 1
    shown = rows[:args.limit]
    print(table(shown))
    if len(rows) > len(shown):
        print(f"... {len(rows) - len(shown)} more; narrow the search or raise --limit")
    pick = args.pick
    if pick is None and args.save and sys.stdin.isatty():
        pick = input("\nNumbers to save (for example 1,3 or 2-4), empty to cancel: ")
    if not (args.save or pick is not None):   # --pick means save
        return 0
    try:
        chosen = parse_pick(pick or "", len(shown))
    except ValueError as e:
        print(f"Bad pick: {e}")
        return 2
    if not chosen:
        print("Nothing saved.")
        return 0
    try:
        save([shown[i]["id"] for i in chosen])
    except ValueError as e:
        print(e)
        return 2
    print(f"Saved {len(chosen)} model(s) to {SAVED.name}; `python -m eval run <suite>` runs them.")
    return 0
