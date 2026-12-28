"""Numbers from the record: python -m leto.stats [--all] [file.jsonl ...]

By default the latest run. `--all` adds up every run, `--requests` lists each request.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .record import FOLDER

Event = dict[str, Any]


def load(paths: Iterable[Path]) -> list[Event]:
    events: list[Event] = []
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue  # the last line of a run that was killed
            event["run"] = path.stem
            events.append(event)
    return events


def at(values: list[float], share: float) -> float:
    """The value that `share` of them do not exceed."""
    ordered = sorted(values)
    return ordered[max(math.ceil(len(ordered) * share), 1) - 1]


def _spread(name: str, values: list[Any], unit: str = "ms") -> list[str]:
    kept = [v for v in values if v is not None]
    if not kept:
        return []
    scale, digits = (1000, 2) if unit == "s" else (1, 0)
    shown = [sum(kept) / len(kept), at(kept, 0.5), at(kept, 0.9), min(kept), max(kept)]
    return [f"  {name:<34}{len(kept):>5}" + "".join(f"{v / scale:>9.{digits}f}" for v in shown) + f"  {unit}"]


def report(events: list[Event], each: bool = False) -> str:
    kinds: dict[str, list[Event]] = defaultdict(list)
    for e in events:
        kinds[e["event"]].append(e)
    ends, models, actions, speech = kinds["end"], kinds["model"], kinds["action"], kinds["speech"]
    out: list[str] = []

    def head(title: str) -> None:
        out.extend(["", title, "-" * len(title)])

    def of(kind: str, field: str) -> list[Any]:
        return [e.get(field) for e in kinds[kind]]

    def share(part: int, whole: int) -> str:
        return f"{part} of {whole} ({part / whole:.0%})" if whole else "none"

    head("Requests")
    out.append(f"  runs {len({e['run'] for e in events})}, requests {len(kinds['request'])}, "
               f"spoken {sum(bool(e.get('spoken')) for e in kinds['request'])}, crashes {len(kinds['crash'])}")
    out += [f"  {name:<34}{share(n, len(ends))}" for name, n in Counter(e["outcome"] for e in ends).most_common()]

    head("Time")
    out.append(f"  {'':<34}{'count':>5}{'mean':>9}{'median':>9}{'90%':>9}{'least':>9}{'most':>9}")
    out += _spread("whole request", [e["ms"] for e in ends], "s")
    out += _spread("talk key held", [1000 * e["held_seconds"] for e in kinds["talk"] if "held_seconds" in e], "s")
    out += _spread("speech: connecting", of("speech", "connect_ms"))
    out += _spread("speech: first words shown", of("speech", "first_words_ms"))
    out += _spread("speech: text after key up", of("speech", "final_ms"))
    out += _spread("working out what was looked at", of("attended", "ms"))
    out += _spread("reading the screen", of("prepared", "ms"))
    out += _spread("model: first sign of an answer", of("model", "first_ms"))
    out += _spread("model: whole answer", of("model", "ms"))
    out += _spread("Prism: a decision", of("prism", "ms"))
    out += _spread("voice: first sound", of("voice", "first_ms"))
    out += _spread("later screenshots", of("screenshot", "ms"))
    out += _spread("waiting for the screen to settle", of("settle", "ms"))
    out += _spread("the person deciding", of("question", "ms"), "s")

    if models:
        head("Model")
        counted = [m for m in models if m.get("tokens_in") is not None]
        fresh = sum(m["tokens_in"] - m["tokens_cached"] for m in counted)
        cached, written = (sum(m[k] for m in counted) for k in ("tokens_cached", "tokens_out"))
        out.append(f"  calls {len(models)}, refused as busy {len(kinds['model_busy'])}")
        out += [f"  {name:<34}{share(n, len(models))}" for name, n in Counter(m["model"] for m in models).most_common()]
        out.append(f"  tokens read {fresh + cached:,} (from cache {cached:,}), written {written:,}")
        out += _spread("tokens read per call", [m["tokens_in"] for m in counted], "tokens")
        out += _spread("tokens written per call", [m["tokens_out"] for m in counted], "tokens")

    head("Money, before GST")
    chat = [m["rupees"] for m in models if m.get("rupees") is not None]
    heard = [s["rupees"] for s in speech if s.get("rupees") is not None]
    aloud, decided = (sum(e.get("rupees") or 0 for e in kinds[k]) for k in ("voice", "prism"))
    together = sum(chat) + sum(heard) + aloud + decided
    out.append(f"  model Rs {sum(chat):.3f} (price known for {share(len(chat), len(models))} calls), "
               f"speech Rs {sum(heard):.3f}, voice Rs {aloud:.3f}, Prism Rs {decided:.4f}, together Rs {together:.3f}")
    if ends:
        out.append(f"  per request Rs {together / len(ends):.3f}")

    if speech:
        head("Speech")
        out.append(f"  audio {sum(s['audio_seconds'] for s in speech):.1f} s, words {sum(s['words'] for s in speech)}, "
                   f"nothing heard {sum(not s['words'] and not s.get('problem') for s in speech)}, "
                   f"errors {sum(bool(s.get('problem')) for s in speech)}")

    if actions:
        head("Actions")
        out.append(f"  {'':<34}{'count':>5}{'worked':>9}{'median':>9}{'most':>9}")
        by: dict[str, list[Event]] = defaultdict(list)
        for a in actions:
            by[a["name"]].append(a)
        for name, some in sorted(by.items(), key=lambda kv: -len(kv[1])):
            times = [a["ms"] for a in some]
            out.append(f"  {name:<34}{len(some):>5}{sum(a['ok'] for a in some) / len(some):>9.0%}"
                       f"{at(times, 0.5):>9.0f}{max(times):>9.0f}  ms")
        wrong = Counter(f"{a['name']}: {str(a['result'])[:90]}" for a in actions if not a["ok"])
        out += [f"  failed {n}x  {what}" for what, n in wrong.most_common(8)]

    if kinds["question"]:
        head("Questions before risky steps")
        out.append("  " + ", ".join(f"{k} {n}" for k, n in Counter(of("question", "answer")).most_common())
                   + f"; answered by voice {sum(e['meaning'] in ('yes', 'no') for e in kinds['spoken_answer'])}")

    checks = kinds["gaze_check"]
    if checks:
        head("Gaze, checked against real clicks")
        out += _spread("off by", [c["off_px"] for c in checks], "px")
        where = Counter(c["inside"] for c in checks)
        total = 0
        for zone in ("red", "orange", "yellow"):
            total += where[zone]
            out.append(f"  click within {zone:<21}{share(total, len(checks))}")

    if each:
        head("Each request")
        for end in ends:
            mine = [e for e in events if (e["run"], e.get("request")) == (end["run"], end["request"])]
            said = next((e["said"] for e in mine if e["event"] == "request"), "")
            tokens = sum(e.get("tokens_in") or 0 for e in mine if e["event"] == "model")
            cost = sum(e.get("rupees") or 0 for e in mine if e["event"] == "model")
            steps = " > ".join(e["name"] + ("" if e["ok"] else " (failed)") for e in mine if e["event"] == "action")
            out += [f"  {end['at'][11:19]}  {end['ms'] / 1000:5.1f} s  {tokens:>7,} tokens  Rs {cost:.3f}  {end['outcome']}",
                    f"            said: {said}", f"            did:  {steps or 'nothing'}", f"            line: {end['line']}"]
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(prog="leto.stats")
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--all", action="store_true", help="every run, not just the latest")
    parser.add_argument("--requests", action="store_true", help="list each request too")
    options = parser.parse_args()
    paths = options.files or sorted(FOLDER.glob("*.jsonl"))
    if not options.files and not options.all:
        paths = paths[-1:]
    if not paths:
        raise SystemExit(f"nothing recorded yet in {FOLDER}")
    sys.stdout.reconfigure(encoding="utf-8")
    print(report(load(paths), options.requests))


if __name__ == "__main__":
    main()
