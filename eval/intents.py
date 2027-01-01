"""Score the intent rules on labelled questions. Run: python -m eval.intents [--split final] [--errors]

Write rules from the errors in dev only. The final questions are for scores only; --errors never prints them."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from app.query.intent import intent_of

DATA = {"dev": Path(__file__).with_name("intents.json"), "final": Path(__file__).with_name("intents_final.json")}


def score(split: str) -> dict:
    rows = json.loads(DATA[split].read_text())
    got = [(r["intent"], intent_of(r["question"]), r["question"]) for r in rows]
    asked, given, right = Counter(a for a, _, _ in got), Counter(g for _, g, _ in got), Counter(a for a, g, _ in got if a == g)
    return {"split": split, "questions": len(rows), "right": sum(right.values()),
            "by_intent": {i: {"questions": n, "found": right[i], "wrongly_given": given[i] - right[i]} for i, n in asked.items()},
            "errors": [x for x in got if x[0] != x[1]]}


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--split", choices=("dev", "final"), default="dev")
    args.add_argument("--errors", action="store_true")
    a = args.parse_args()
    out = score(a.split)
    errors = out.pop("errors")
    print(json.dumps(out, indent=1))
    if a.errors and a.split == "dev":
        for asked, given, question in errors:
            print(f"{asked:>11} -> {given:<11} {question}")
