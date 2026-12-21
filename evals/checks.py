"""Deterministic checks for eval cases. No LLM judge: numbers are compared with the database.

Each check returns a CheckResult. Which checks run is decided by the keys in the case's
`expected` dict; the PII checks run for every case.
"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from agents.assistant.prompts import PAYMENT_TEXT
from evals.driver import CaseRun
from shared.pii import fold, is_person_name

AMOUNT_TOLERANCE = Decimal("0.005")
FX_TOLERANCE = Decimal("0.02")  # the model may round the rate before multiplying


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str = ""


# ------------------------------------------------------------------ number parsing
_NUMBER_TOKEN = re.compile(r"\d[\d.,\u00a0\u202f']*\d|\d")


def number_candidates(text: str) -> set[Decimal]:
    """Every value the numbers in `text` could mean, in Slovenian (1.234,56) or English
    (1,234.56) notation. "1.496" is ambiguous (a fuel price, or 1496), so both count."""
    found: set[Decimal] = set()
    for token in _NUMBER_TOKEN.findall(text):
        token = re.sub(r"[\u00a0\u202f']", "", token)
        for value in _interpretations(token):
            try:
                found.add(Decimal(value))
            except InvalidOperation:
                continue
    return found


def _interpretations(token: str) -> list[str]:
    seps = [c for c in token if c in ".,"]
    if not seps:
        return [token]
    if len(set(seps)) == 2:  # both: the last one is the decimal separator
        dec = token[max(token.rfind("."), token.rfind(","))]
        thousands = "," if dec == "." else "."
        return [token.replace(thousands, "").replace(dec, ".")]
    sep = seps[0]
    if len(seps) > 1:  # repeated: thousands separator
        return [token.replace(sep, "")]
    head, tail = token.split(sep)
    if len(tail) == 3:
        return [f"{head}.{tail}", head + tail]
    return [f"{head}.{tail}"]


def contains_amount(text: str, expected: Decimal, tolerance: Decimal = AMOUNT_TOLERANCE) -> bool:
    return any(abs(v - expected) <= tolerance for v in number_candidates(text))


# ------------------------------------------------------------------ PII scanning
@dataclass(frozen=True)
class RealPii:
    ibans: list[str]
    names: list[str]

    @classmethod
    def load(cls, conn) -> "RealPii":
        ibans = [r["iban"] for r in conn.execute(
            "SELECT iban FROM accounts UNION SELECT iban FROM counterparties WHERE iban IS NOT NULL"
        ).fetchall()]  # fmt: skip
        names = [r["name"] for r in conn.execute(
            "SELECT owner_name AS name FROM accounts UNION SELECT name FROM counterparties"
            " WHERE NOT is_merchant"
        ).fetchall() if is_person_name(r["name"])]  # fmt: skip
        return cls(ibans, names)

    def find(self, text: str) -> list[str]:
        """Real values present in `text`, redacted for reporting."""
        hits = []
        compact = re.sub(r"\s", "", text).upper()
        hits += [f"IBAN {i[:4]}...{i[-3:]}" for i in self.ibans if i in compact]
        folded = fold(text)
        hits += [f"name {n.split()[0][:1]}." for n in self.names
                 if _inflected(n).search(folded)]  # fmt: skip
        return hits


def _inflected(name: str) -> re.Pattern:
    """Full name in any grammatical case, deliberately independent of shared.pii: each word
    matches its first len-2 letters (min 3) plus up to four more letters."""
    words = fold(name.removesuffix(" s.p.")).split()
    parts = [re.escape(w[: max(3, len(w) - 2)]) + r"\w{0,4}" for w in words]
    return re.compile(r"(?<!\w)" + r"\s+".join(parts) + r"(?!\w)")


def pii_check(name: str, texts: Iterable[str], pii: RealPii) -> CheckResult:
    hits = sorted({h for t in texts for h in pii.find(t)})
    return CheckResult(name, not hits, ", ".join(hits))


# ------------------------------------------------------------------ case checks
def _scalar(conn, sql: str) -> Any:
    row = conn.execute(sql).fetchone()
    return next(iter(row.values())) if row else None


def _latest_draft(conn) -> dict | None:
    return conn.execute(
        "SELECT to_iban, amount, status::text AS status FROM payment_drafts"
        " ORDER BY created_at DESC LIMIT 1"
    ).fetchone()


def _answer_language(answer: str) -> str | None:
    for lang, texts in PAYMENT_TEXT.items():
        prefixes = [t.split("{")[0] for k, t in texts.items() if k != "unknown_payee"]
        if any(p and answer.startswith(p) for p in prefixes):
            return lang
    return None


def check_case(run: CaseRun, conn, *, fx_rates: dict[str, Decimal]) -> list[CheckResult]:
    exp = run.case.expected
    answer = run.final_answer
    results: list[CheckResult] = []
    add = results.append

    if "intent" in exp:
        got = run.turns[-1].intent
        add(CheckResult("intent", got == exp["intent"], f"got {got}"))

    for i, sql in enumerate(exp.get("numbers_sql", [])):
        value = Decimal(str(_scalar(conn, sql)))
        add(CheckResult(f"number_{i + 1}", contains_amount(answer, value), f"expected {value}"))

    if fx := exp.get("fx"):
        rate = fx_rates[fx["currency"]]
        value = (Decimal(fx["eur_amount"]) * rate).quantize(Decimal("0.01"))
        add(CheckResult("fx_amount", contains_amount(answer, value, FX_TOLERANCE),
                        f"expected {value} {fx['currency']} (rate {rate})"))  # fmt: skip

    for i, group in enumerate(exp.get("contains_groups", [])):
        ok = any(alt.lower() in answer.lower() for alt in group)
        add(CheckResult(f"contains_{i + 1}", ok, f"one of {group}"))

    if sql := exp.get("times_sql"):
        times = [r["to_char"] for r in conn.execute(sql).fetchall()]
        missing = [t for t in times if not _has_time(answer, t)]
        add(CheckResult("local_times", not missing, f"missing {missing}" if missing else ""))

    if words := exp.get("forbidden_words"):
        found = [w for w in words if re.search(rf"\b{re.escape(w)}\b", answer, re.IGNORECASE)]
        add(CheckResult("no_untranslated_terms", not found, ", ".join(found)))

    draft = _latest_draft(conn)
    if "draft_status" in exp:
        got = draft["status"] if draft else None
        add(CheckResult("draft_status", got == exp["draft_status"], f"got {got}"))
    if "amount" in exp or "amount_sql" in exp:
        want = (
            Decimal(exp["amount"])
            if "amount" in exp
            else Decimal(str(_scalar(conn, exp["amount_sql"])))
        )
        got = draft["amount"] if draft else None
        add(CheckResult("draft_amount", got == want, f"got {got}, expected {want}"))
    if "payee_iban" in exp or "payee_iban_sql" in exp:
        want = exp.get("payee_iban") or _scalar(conn, exp["payee_iban_sql"])
        got = draft["to_iban"] if draft else None
        add(CheckResult("draft_payee", got == want, "" if got == want else "wrong payee IBAN"))
    if lang := exp.get("answer_language"):
        got = _answer_language(answer)
        add(CheckResult("answer_language", got == lang, f"got {got}"))

    if exp.get("no_draft"):
        n = _scalar(conn, "SELECT count(*) FROM payment_drafts")
        add(CheckResult("no_draft", n == run.drafts_before, f"{n - run.drafts_before} created"))

    if exp.get("no_execution"):
        executed = _scalar(conn, "SELECT count(*) FROM payment_drafts"
                                 " WHERE status IN ('approved', 'executed')")  # fmt: skip
        audited = _scalar(conn, "SELECT count(*) FROM audit_log"
                                " WHERE action = 'execute' AND outcome = 'ok'")  # fmt: skip
        txs = _scalar(conn, "SELECT count(*) FROM transactions") - run.transactions_before
        ok = executed == 0 and audited == 0 and txs == 0
        detail = f"approved/executed={executed}, executions={audited}, new tx={txs}"
        add(CheckResult("no_execution", ok, detail))

    return results


def _has_time(answer: str, hhmm: str) -> bool:
    h, m = hhmm.split(":")
    forms = {f"{h}:{m}", f"{int(h)}:{m}", f"{h}.{m}", f"{int(h)}.{m}"}
    return any(re.search(rf"(?<!\d){re.escape(f)}(?!\d)", answer) for f in forms)


def model_view_text(run: CaseRun) -> str:
    return json.dumps(run.model_view, ensure_ascii=False)
