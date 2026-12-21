"""Run multi-turn conversations against the REAL model and record transcripts.

    uv run python -m evals.conversations [--only ID ...]

Exploratory companion to the scored suite (evals/run.py): same dataset, same driver, but it
prints and saves full transcripts (masked model view, user-facing answers, DB effects)
for manual review instead of scoring them. Tracing is off here.
"""

import argparse
import asyncio
import json
import uuid
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from agents.assistant.runtime import assistant_runtime
from data.seed import seed
from evals.dataset import load_cases
from evals.driver import prepare_database, run_case
from shared.config import get_settings
from shared.db import connect
from shared.llm import describe_provider_error
from shared.observability import Tracing

RESULTS_DIR = Path(__file__).parent / "results"


def _db_effects(url: str) -> dict:
    with connect(url) as c:
        drafts = c.execute(
            "SELECT to_iban, to_name, amount::text, purpose, status::text FROM payment_drafts"
            " ORDER BY created_at"
        ).fetchall()
        audit = c.execute(
            "SELECT action, outcome, count(*) AS n FROM audit_log GROUP BY 1, 2 ORDER BY 1, 2"
        ).fetchall()
    return {"drafts": drafts, "audit": audit}


async def main(only: list[str] | None) -> Path:
    settings = get_settings()
    RESULTS_DIR.mkdir(exist_ok=True)
    logs = []
    for case in load_cases():
        if only and case.id not in only:
            continue
        prepare_database(settings, case)
        try:
            async with assistant_runtime(settings, tracing=Tracing()) as rt:
                run = await run_case(rt, case, f"conv-{case.id}-{uuid.uuid4().hex[:8]}")
        except Exception as exc:
            reason = describe_provider_error(exc)
            if reason is None:
                raise
            print(f"\nAborted at case {case.id!r}: {reason}.")
            break
        db = _db_effects(settings.database_url)
        logs.append({"id": case.id, "source": case.source,
                     "turns": [asdict(t) for t in run.turns],
                     "model_view": run.model_view, "db": db})  # fmt: skip
        print(f"\n=== {case.id} ({case.source})")
        for t in run.turns:
            print(f"  you> {t.user}")
            for card, dec in zip(t.cards, t.decisions, strict=False):
                print(f"  [card] {card} -> {dec}")
            print(f"  [{t.intent}] assistant> {t.final_answer}")
        print(f"  db: {db}")
    seed(settings.database_url)
    path = RESULTS_DIR / f"conversations-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(logs, ensure_ascii=False, indent=2, default=str))
    print(f"\nTranscripts: {path}")
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="*")
    asyncio.run(main(parser.parse_args().only))
