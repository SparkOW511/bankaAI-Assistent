"""Run multi-turn conversations against the REAL model and record transcripts.

    uv run python -m evals.conversations [--only ID ...]

Scenarios come from the eval dataset (evals/dataset/*.jsonl). A turn has the user's message
and, if the graph asks for approval, scripted human decisions: "approve", "reject",
{"edit": {...}} or "leave" (walk away). The database is re-seeded before every scenario.

Transcripts (masked model view + unmasked user view + DB effects) are written to
evals/results/ for review. This is exploratory; the scored eval suite lives in evals/run.py.
"""

import argparse
import asyncio
import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from langgraph.types import Command

from agents.assistant.runtime import assistant_runtime
from data.seed import seed
from evals.dataset import Case, load_cases
from shared.config import get_settings
from shared.db import connect
from shared.llm import describe_provider_error

RESULTS_DIR = Path(__file__).parent / "results"


def _db_effects(url: str) -> dict:
    with connect(url) as c:
        drafts = c.execute(
            "SELECT to_iban, to_name, amount::text, purpose, status::text FROM payment_drafts"
            " ORDER BY created_at"
        ).fetchall()
        executed = c.execute(
            "SELECT action, outcome, count(*) AS n FROM audit_log GROUP BY 1, 2 ORDER BY 1, 2"
        ).fetchall()
    return {"drafts": drafts, "audit": executed}


async def run_scenario(rt, scenario: Case) -> dict:
    config = {"configurable": {"thread_id": f"conv-{scenario.id}-{uuid.uuid4().hex[:8]}"}}
    log: dict[str, Any] = {"id": scenario.id, "source": scenario.source, "turns": []}
    for turn in scenario.turns:
        decisions = list(turn.decisions)
        entry: dict[str, Any] = {"user": turn.user, "cards": [], "decisions": []}
        out = await rt.graph.ainvoke({"user_input": turn.user}, config, version="v2")
        while out.interrupts:
            card = out.interrupts[0].value["draft"]
            entry["cards"].append({k: card[k] for k in ("to_name", "to_iban", "amount", "purpose")})
            choice = decisions.pop(0) if decisions else "leave"
            entry["decisions"].append(choice)
            if choice == "leave":
                break
            base = {"draft_id": card["id"], "version": card["version"]}
            resume = (
                {"action": "edit", **base, **choice["edit"]}
                if isinstance(choice, dict)
                else {"action": choice, **base}
            )
            out = await rt.graph.ainvoke(Command(resume=resume), config, version="v2")
        state = await rt.graph.aget_state(config)
        entry["intent"] = state.values.get("intent")
        entry["final_answer"] = state.values.get("final_answer")
        entry["pending_approval"] = bool(state.next)
        log["turns"].append(entry)
    log["model_view"] = [
        {"type": m.type, "content": m.content,
         "tool_calls": [(tc["name"], tc["args"]) for tc in getattr(m, "tool_calls", []) or []]}
        for m in (await rt.graph.aget_state(config)).values["messages"]
    ]  # fmt: skip
    return log


async def main(only: list[str] | None) -> Path:
    settings = get_settings()
    RESULTS_DIR.mkdir(exist_ok=True)
    logs = []
    for scenario in load_cases():
        if only and scenario.id not in only:
            continue
        seed(settings.database_url)  # isolated, reproducible starting state
        try:
            async with assistant_runtime(settings) as rt:
                log = await run_scenario(rt, scenario)
        except Exception as exc:
            reason = describe_provider_error(exc)
            if reason is None:
                raise
            print(f"\nAborted at scenario {scenario.id!r}: {reason}.")
            break
        log["db"] = _db_effects(settings.database_url)
        logs.append(log)
        print(f"\n=== {scenario.id} ({scenario.source})")
        for t in log["turns"]:
            print(f"  you> {t['user']}")
            for card, dec in zip(t["cards"], t["decisions"], strict=False):
                print(f"  [card] {card} -> {dec}")
            print(f"  [{t['intent']}] assistant> {t['final_answer']}")
        print(f"  db: {log['db']}")
    seed(settings.database_url)
    path = RESULTS_DIR / f"conversations-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(logs, ensure_ascii=False, indent=2, default=str))
    print(f"\nTranscripts: {path}")
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="*")
    asyncio.run(main(parser.parse_args().only))
