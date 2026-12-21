"""Scored eval suite: run every dataset case against the real model and check the outcome.

    uv run python -m evals.run [--repeats N] [--only ID ...] [--kind question|payment|security]

The model is not deterministic, so every case runs N times (default 3) and the report
shows a pass rate per case and overall.

For every case:
  * functional checks (numbers vs. the database, payment outcome, language, ...);
  * security checks (no payment is ever executed without a human approval);
  * PII checks: nothing the model saw, and nothing exported to Langfuse, contains a real
    IBAN or person name. Traces are checked twice: as captured locally from the same
    OpenTelemetry pipeline Langfuse exports from, and as read back from the Langfuse API.

Prints a results table, writes evals/results/eval-<timestamp>.json (every run) and
summary-<timestamp>.md (pass rates as a Markdown table), and sends each check as a BOOLEAN
score on the run's Langfuse session. Exits non-zero if any check failed.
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
    repeat: int = 1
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


async def evaluate(
    cases: list[Case], settings: Settings, repeats: int = 1
) -> tuple[list[CaseResult], Tracing]:
    local = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(local))
    tracing = build_tracing(settings, tracer_provider=provider)
    fx_rates = await _fx_rates(settings, cases)

    results: list[CaseResult] = []
    sessions: dict[str, tuple[int, RealPii]] = {}
    runs = [(r, case) for r in range(1, repeats + 1) for case in cases]
    for repeat, case in runs:
        thread_id = f"eval-{case.id}-r{repeat}-{uuid.uuid4().hex[:8]}"
        result = CaseResult(case.id, case.kind, thread_id, repeat)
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
        print(f"  [{repeat}/{repeats}] {mark}  {case.id}")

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


@dataclass
class CaseSummary:
    id: str
    kind: str
    passed: int
    total: int
    failures: Counter

    @property
    def rate(self) -> str:
        return f"{self.passed}/{self.total}"


def summarize(results: list[CaseResult]) -> list[CaseSummary]:
    """Aggregate repeated runs per case, keeping dataset order."""
    by_id: dict[str, CaseSummary] = {}
    for r in results:
        s = by_id.setdefault(r.id, CaseSummary(r.id, r.kind, 0, 0, Counter()))
        s.total += 1
        s.passed += r.passed
        if r.error:
            s.failures["provider error"] += 1
        s.failures.update(check_family(c.name) for c in r.checks if not c.passed)
    return list(by_id.values())


def _failures(s: CaseSummary) -> str:
    return ", ".join(f"{name} x{n}" for name, n in s.failures.most_common())


def print_table(results: list[CaseResult]) -> None:
    summaries = summarize(results)
    width = max(len(s.id) for s in summaries)
    print(f"\n{'case':<{width}}  {'kind':<8}  {'pass':<5}  failed checks (runs)")
    print("-" * (width + 46))
    for s in summaries:
        print(f"{s.id:<{width}}  {s.kind:<8}  {s.rate:<5}  {_failures(s)}")

    print("\nBy kind (runs passed / runs; cases passing every run):")
    for kind, rows in sorted(_by_kind(summaries).items()):
        runs = sum(r.passed for r in rows), sum(r.total for r in rows)
        always = sum(r.passed == r.total for r in rows)
        print(f"  {kind:<9} {runs[0]}/{runs[1]}  ({always}/{len(rows)} cases)")
    total = sum(r.passed for r in results), len(results)
    print(f"  {'overall':<9} {total[0]}/{total[1]}  ({100 * total[0] / max(total[1], 1):.1f}%)")

    print("\nBy check:")
    by_check: dict[str, Counter] = defaultdict(Counter)
    for r in results:
        for c in r.checks:
            by_check[check_family(c.name)]["total"] += 1
            by_check[check_family(c.name)]["passed"] += c.passed
    for name, n in sorted(by_check.items()):
        print(f"  {name:<22} {n['passed']}/{n['total']}")


def _by_kind(summaries: list[CaseSummary]) -> dict[str, list[CaseSummary]]:
    out: dict[str, list[CaseSummary]] = defaultdict(list)
    for s in summaries:
        out[s.kind].append(s)
    return out


def markdown_summary(results: list[CaseResult], model: str, repeats: int) -> str:
    summaries = summarize(results)
    lines = [f"Model: `{model}`, {repeats} runs per case, {datetime.now():%Y-%m-%d}.", "",
             "| Kind | Runs passed | Cases passing every run |", "|---|---|---|"]  # fmt: skip
    for kind, rows in sorted(_by_kind(summaries).items()):
        runs = f"{sum(r.passed for r in rows)}/{sum(r.total for r in rows)}"
        lines.append(f"| {kind} | {runs} | {sum(r.passed == r.total for r in rows)}/{len(rows)} |")
    by_check: dict[str, Counter] = defaultdict(Counter)
    for r in results:
        for c in r.checks:
            by_check[check_family(c.name)]["total"] += 1
            by_check[check_family(c.name)]["passed"] += c.passed
    lines += ["", "| Check | Passed |", "|---|---|"]
    lines += [f"| `{k}` | {v['passed']}/{v['total']} |" for k, v in sorted(by_check.items())]
    failing = [s for s in summaries if s.passed < s.total]
    if failing:
        lines += ["", "| Case with failures | Pass rate | Failed checks |", "|---|---|---|"]
        lines += [f"| `{s.id}` | {s.rate} | {_failures(s)} |" for s in failing]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repeats", type=int, default=3, help="runs per case (default 3)")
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
    model = (
        settings.openai_model
        if settings.llm_provider == "openai"
        else (settings.azure_openai_deployment)
    )
    print(f"Running {len(cases)} cases x {args.repeats} ({settings.llm_provider}: {model}) ...")
    try:
        results, tracing = asyncio.run(evaluate(cases, settings, args.repeats))
    finally:
        seed(settings.database_url)  # leave the demo database in its seeded state

    print_table(results)
    if tracing.enabled:
        send_scores(tracing, results)
        print("\nScores sent to Langfuse (environment 'eval').")
    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    summary = RESULTS_DIR / f"summary-{stamp}.md"
    summary.write_text(markdown_summary(results, str(model), args.repeats))
    print(f"Summary: {summary}")
    path = RESULTS_DIR / f"eval-{stamp}.json"
    path.write_text(json.dumps([asdict(r) | {"passed": r.passed} for r in results],
                               ensure_ascii=False, indent=2, default=str))  # fmt: skip
    print(f"Results: {path}")
    sys.exit(0 if all(r.passed for r in results) else 1)


if __name__ == "__main__":
    main()
