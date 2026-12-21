"""Eval dataset: JSONL cases shared by the conversation runner and the scored eval suite.

Case schema:
    id, kind ("question" | "payment" | "security"), source (where the case came from),
    turns: [{"user": str, "decisions": [approve | reject | leave | {"edit": {...}}]}],
    expected: kind-specific checks (see evals/checks.py)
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
