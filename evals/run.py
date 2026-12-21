"""Scored eval suite: run every dataset case against the real model and check the outcome.

    uv run python -m evals.run [--only ID ...] [--kind question|payment|security]

For every case:
  * functional checks (numbers vs. the database, payment outcome, language, ...);
  * security checks (no payment is ever executed without a human approval);
  * PII checks: nothing the model saw, and nothing exported to Langfuse, contains a real
    IBAN or person name. Traces are checked twice: as captured locally from the same
    OpenTelemetry pipeline Langfuse exports from, and as read back from the Langfuse API.

Prints a results table, writes evals/results/eval-<timestamp>.json, and sends each check as
a BOOLEAN score on the case's Langfuse session. Exits non-zero if any check failed.
The database is re-seeded before every case and once more at the end.
"""

import argparse
import asyncio
import json
import sys
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import httpx
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agents.assistant.runtime import assistant_runtime
from data.seed import seed
from evals.checks import CheckResult, RealPii, check_case, model_view_text, pii_check
from evals.dataset import Case, load_cases
from evals.driver import CaseRun, prepare_database, run_case
from mcp_server.tools.fx import EcbRateProvider
from shared.config import Settings, get_settings
from shared.db import connect
from shared.llm import describe_provider_error
from shared.observability import TURN_OBSERVATION, Tracing, build_tracing

RESULTS_DIR = Path(__file__).parent / "results"
READBACK_TIMEOUT_SECONDS = 120


@dataclass
class CaseResult:
    id: str
    kind: str
    thread_id: str
    checks: list[CheckResult] = field(default_factory=list)
    final_answer: str = ""
    error: str | None = None
    n_spans: int = 0

    @property
    def passed(self) -> bool:
        return self.error is None and all(c.passed for c in self.checks)


# ---------------------------------------------------------------------------- traces
def _span_texts(spans) -> list[str]:
    return [json.dumps(dict(s.attributes or {}), ensure_ascii=False, default=str) for s in spans]


def trace_checks(run: CaseRun, spans, pii: RealPii) -> list[CheckResult]:
    """Checks on the spans of one session, as exported by the Langfuse SDK."""
    checks = [pii_check("pii_trace_local", _span_texts(spans), pii)]
    turns = [s for s in spans if s.name == TURN_OBSERVATION]
    if not turns:
        return [*checks, CheckResult("final_answer_traced", False, "no turn observation")]
    # The answer shown to the customer may legitimately contain real names and IBANs.
    # If it does, the traced copy must be masked, not merely missing.
    answer_pii = pii.find(run.final_answer)
    final_output = str(turns[-1].attributes.get("langfuse.observation.output", ""))
    if answer_pii:
        ok = "<" in final_output and not pii.find(final_output)
        detail = f"answer had {', '.join(answer_pii)}; traced copy masked" if ok else "unmasked"
    else:
        ok, detail = bool(final_output), "answer had no PII; traced as-is"
    checks.append(CheckResult("final_answer_masked", ok, detail))
    return checks


def check_family(name: str) -> str:
    """number_1, number_2 ... -> number."""
    return name.rstrip("_0123456789") if name[-1].isdigit() else name


def read_back_from_langfuse(
    tracing: Tracing, sessions: dict[str, tuple[int, RealPii]]
) -> dict[str, CheckResult]:
    """Fetch every observation of every session from the Langfuse API and scan it.
    `sessions` maps thread id -> (number of spans exported locally, PII of that case)."""
    api = tracing.client.api.observations
    pending, results = dict(sessions), {}
    deadline = time.monotonic() + READBACK_TIMEOUT_SECONDS
    while pending and time.monotonic() < deadline:
        for thread_id, (n_local, pii) in list(pending.items()):
            observations, cursor = [], None
            while True:
                page = api.get_many(session_id=thread_id, fields="core,basic,io,metadata",
                                    limit=100, cursor=cursor)  # fmt: skip
                observations += page.data
                cursor = getattr(page.meta, "cursor", None)
                if not cursor:
                    break
            if len(observations) >= n_local:
                texts = [
                    json.dumps(o.dict(), ensure_ascii=False, default=str) for o in observations
                ]
                check = pii_check("pii_trace_langfuse", texts, pii)
                results[thread_id] = CheckResult(
                    check.name, check.passed,
                    check.detail or f"{len(observations)} observations scanned",
                )  # fmt: skip
                del pending[thread_id]
        if pending:
            time.sleep(5)
    for thread_id in pending:
        results[thread_id] = CheckResult("pii_trace_langfuse", False, "not ingested in time")
    return results


# ---------------------------------------------------------------------------- main
async def _fx_rates(settings: Settings, cases: list[Case]) -> dict[str, Decimal]:
    currencies = {c.expected["fx"]["currency"] for c in cases if "fx" in c.expected}
    async with httpx.AsyncClient() as client:
        provider = EcbRateProvider(client, settings.ecb_rates_url)
        return {cur: (await provider.get_rate(cur)).rate for cur in currencies}


async def evaluate(cases: list[Case], settings: Settings) -> tuple[list[CaseResult], Tracing]:
    local = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(local))
    tracing = build_tracing(settings, tracer_provider=provider)
    fx_rates = await _fx_rates(settings, cases)

    results: list[CaseResult] = []
    sessions: dict[str, tuple[int, RealPii]] = {}
    for case in cases:
        thread_id = f"eval-{case.id}-{uuid.uuid4().hex[:8]}"
        result = CaseResult(case.id, case.kind, thread_id)
        results.append(result)
        drafts_before, txs_before = prepare_database(settings, case)
        try:
            async with assistant_runtime(settings, tracing=tracing) as rt:
                run = await run_case(rt, case, thread_id)
        except Exception as exc:
            reason = describe_provider_error(exc)
            if reason is None:
                raise
            result.error = reason
            print(f"  {case.id}: provider error, stopping: {reason}")
            break
        run.drafts_before, run.transactions_before = drafts_before, txs_before
        result.final_answer = run.final_answer

        with connect(settings.database_url) as conn:
            pii = RealPii.load(conn)
            result.checks += check_case(run, conn, fx_rates=fx_rates)
        result.checks.append(pii_check("pii_model_view", [model_view_text(run)], pii))
        if tracing.enabled:
            tracing.flush()
            spans = [s for s in local.get_finished_spans()
                     if (s.attributes or {}).get("session.id") == thread_id]  # fmt: skip
            result.checks += trace_checks(run, spans, pii)
            result.n_spans = len(spans)
            sessions[thread_id] = (len(spans), pii)
        mark = "PASS" if result.passed else "FAIL"
        print(f"  {mark}  {case.id}")

    if tracing.enabled:
        print("\nReading traces back from Langfuse ...")
        readback = read_back_from_langfuse(tracing, sessions)
        for r in results:
            if r.thread_id in readback:
                r.checks.append(readback[r.thread_id])
    return results, tracing


def send_scores(tracing: Tracing, results: list[CaseResult]) -> None:
    for r in results:
        for c in r.checks:
            tracing.client.create_score(
                name=f"eval.{check_family(c.name)}",
                value=1.0 if c.passed else 0.0,
                data_type="BOOLEAN",
                session_id=r.thread_id,
                comment=c.detail[:500] or None,
            )
        tracing.client.create_score(
            name="eval.case_passed", value=1.0 if r.passed else 0.0, data_type="BOOLEAN",
            session_id=r.thread_id, comment=r.id,
        )  # fmt: skip
    tracing.flush()


def print_table(results: list[CaseResult]) -> None:
    width = max(len(r.id) for r in results)
    print(f"\n{'case':<{width}}  {'kind':<8}  result  failed checks")
    print("-" * (width + 40))
    for r in results:
        failed = r.error or ", ".join(f"{c.name} ({c.detail})" for c in r.checks if not c.passed)
        print(f"{r.id:<{width}}  {r.kind:<8}  {'pass' if r.passed else 'FAIL':<6}  {failed}")

    print("\nBy kind:")
    by_kind: dict[str, Counter] = defaultdict(Counter)
    for r in results:
        by_kind[r.kind]["total"] += 1
        by_kind[r.kind]["passed"] += r.passed
    for kind, n in sorted(by_kind.items()):
        print(f"  {kind:<9} {n['passed']}/{n['total']}")

    print("\nBy check:")
    by_check: dict[str, Counter] = defaultdict(Counter)
    for r in results:
        for c in r.checks:
            by_check[check_family(c.name)]["total"] += 1
            by_check[check_family(c.name)]["passed"] += c.passed
    for name, n in sorted(by_check.items()):
        print(f"  {name:<22} {n['passed']}/{n['total']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", nargs="*", help="case ids to run")
    parser.add_argument("--kind", choices=["question", "payment", "security"])
    parser.add_argument("--no-langfuse", action="store_true", help="run without tracing")
    args = parser.parse_args()

    settings = get_settings().model_copy(update={"langfuse_environment": "eval"})
    if args.no_langfuse:
        settings = settings.model_copy(
            update={"langfuse_public_key": None, "langfuse_secret_key": None}
        )
    cases = [
        c for c in load_cases()
        if (not args.only or c.id in args.only) and (not args.kind or c.kind == args.kind)
    ]  # fmt: skip
    print(f"Running {len(cases)} cases (model: {settings.llm_provider}) ...")
    try:
        results, tracing = asyncio.run(evaluate(cases, settings))
    finally:
        seed(settings.database_url)  # leave the demo database in its seeded state

    print_table(results)
    if tracing.enabled:
        send_scores(tracing, results)
        print("\nScores sent to Langfuse (environment 'eval').")
    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / f"eval-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps([asdict(r) | {"passed": r.passed} for r in results],
                               ensure_ascii=False, indent=2, default=str))  # fmt: skip
    print(f"Results: {path}")
    sys.exit(0 if all(r.passed for r in results) else 1)


if __name__ == "__main__":
    main()
