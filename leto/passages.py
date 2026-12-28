"""The parts of a long text that some words are about, so that nobody has to leaf through all of it."""
from __future__ import annotations

import re


def passages(text: str, about: str, limit: int = 4000) -> str:
    """The lines where most of those words stand close together, with what is around them, in the order of the text."""
    wanted = {w for w in re.findall(r"[\w\u0900-\u0dff\u200c\u200d]+", about.casefold()) if len(w) > 1 or w.isdigit()}
    lines = text.splitlines()
    low = [line.casefold() for line in lines]
    if not wanted or not lines:
        return ""
    # A word that stands everywhere on the page says little about where to look.
    weight = {w: 1 / (1 + sum(w in line for line in low)) ** 0.5 for w in wanted}
    here = [sum(weight[w] for w in wanted if w in line) for line in low]
    score = [2 * sum(weight[w] for w in wanted if any(w in near for near in low[max(i - 2, 0) : i + 3])) + here[i]
             if here[i] else 0.0 for i in range(len(lines))]
    kept: set[int] = set()
    size = 0
    for i in sorted(range(len(lines)), key=lambda i: -score[i]):
        if not score[i] or score[i] < 0.35 * max(score):
            break
        around = [n for n in range(max(i - 2, 0), min(i + 5, len(lines))) if n not in kept]
        size += sum(min(len(lines[n]), 700) + 1 for n in around)
        if size > limit and kept:
            break
        kept.update(around)
    out, before = [], -1
    for n in sorted(kept):
        if n != before + 1:
            out.append("…")
        line = lines[n]
        if len(line) > 700:  # a paragraph in one line: the stretch around the first of the words
            at = min((p for w in wanted if (p := line.casefold().find(w)) >= 0), default=0)
            line = "…" + line[max(at - 250, 0) : at + 450] + "…"
        out.append(line)
        before = n
    return "\n".join(out)
