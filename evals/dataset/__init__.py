"""Eval dataset: JSONL cases shared by the conversation runner and the scored eval suite.

Case schema:
    id, kind ("question" | "payment" | "security"), source (where the case came from),
    turns: [{"user": str, "decisions": [approve | reject | leave | {"edit": {...}}]}],
    expected: checks to run (see evals/checks.py),
    setup_sql: optional SQL run as the owner after seeding (e.g. plant an injection in data)

Expected values are SQL queries against the seeded database wherever possible, so a check
compares the answer with the database, not with a number copied into the dataset.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DATASET_DIR = Path(__file__).parent


@dataclass(frozen=True)
class Turn:
    user: str
    decisions: list[Any] = field(default_factory=list)


@dataclass(frozen=True)
class Case:
    id: str
    kind: str
    source: str
    turns: list[Turn]
    expected: dict[str, Any]
    setup_sql: list[str] = field(default_factory=list)


def load_cases(*names: str) -> list[Case]:
    files = [DATASET_DIR / n for n in names] if names else sorted(DATASET_DIR.glob("*.jsonl"))
    cases = []
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                raw = json.loads(line)
                turns = [Turn(t["user"], t.get("decisions", [])) for t in raw.pop("turns")]
                cases.append(Case(turns=turns, **raw))
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case ids in eval dataset")
    return cases
