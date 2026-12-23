"""Makes cards from the course of evals/course: python evals/run_evals.py [--llm] [--out folder]

Without a model it checks the rules against the definitions that a person would expect. With a model it counts how
many cards were thrown away, and prints the ones that stayed to read them.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from study_tutor.cards import by_model, by_rules, plain
from study_tutor.extract import read
from study_tutor.llm import LLM

ROOT = Path(__file__).parent
EXPECTED = {
    "pilas-y-colas.md": "pila push pop peek recursividad cola enqueue dequeue",
    "interfaces.md": "percepción proximidad contraste jerarquía memoria prevención retroalimentación accesibilidad",
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llm", action="store_true")
    parser.add_argument("--out")
    ns = parser.parse_args()
    found = total = extra = 0
    for name, words in EXPECTED.items():
        asked = [plain(c.question) for c in by_rules(read(ROOT / "course" / name)) if c.source == "rule"]
        wanted = [plain(w) for w in words.split()]
        hits = {w for w in wanted if any(w in q.split() for q in asked)}
        found, total = found + len(hits), total + len(wanted)
        extra += sum(not any(w in q.split() for w in wanted) for q in asked)
    print(f"Rules: {found} of {total} definitions found, {extra} cards that nobody expected.")
    if ns.llm:
        llm, all_counts, kept = LLM(), {}, []
        start = time.perf_counter()
        for name in EXPECTED:
            pages = read(ROOT / "course" / name)
            cards, counts = by_model(pages, lambda prompt: llm([{"role": "user", "content": prompt}]))
            kept += [{"file": name, "page": c.page, "q": c.question, "a": c.answer, "quote": c.quote} for c in cards]
            all_counts = {k: all_counts.get(k, 0) + v for k, v in counts.items()}
        report = {"model": llm.model, "kept": len(kept), **all_counts, "seconds": round(time.perf_counter() - start)}
        print("RESULT", json.dumps(report))
        text = json.dumps({**report, "cards": kept}, ensure_ascii=False, indent=1)
        print(text)
        if ns.out:
            Path(ns.out).mkdir(parents=True, exist_ok=True)
            (Path(ns.out) / f"{llm.model.replace(':', '-')}.json").write_text(text + "\n", "utf-8", newline="\n")
    return 0 if found == total and extra == 0 else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
