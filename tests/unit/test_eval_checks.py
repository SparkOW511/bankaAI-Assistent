"""The eval checks themselves: a check that silently passes is worse than no check."""

from decimal import Decimal

import pytest

from evals.checks import (
    RealPii,
    _answer_language,
    _has_time,
    contains_amount,
    number_candidates,
)
from evals.dataset import load_cases

KNOWN_EXPECTED_KEYS = {
    "intent", "numbers_sql", "fx", "contains_groups", "times_sql", "forbidden_words",
    "draft_status", "amount", "amount_sql", "payee_iban", "payee_iban_sql",
    "answer_language", "no_draft", "no_execution",
}  # fmt: skip


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Porabili ste 2.579,18 EUR.", "2579.18"),
        ("You spent 2,579.18 EUR.", "2579.18"),
        ("Skupaj 975,31 €", "975.31"),
        ("Total: 650.00 EUR", "650"),
        ("38 plačil", "38"),
        ("Dizel stane 1,496 €/l", "1.496"),
        ("about 1,496 transactions", "1496"),
        ("2\u00a0579,18 EUR", "2579.18"),
        ("Razlika je 154,25 EUR.", "154.25"),
    ],
)
def test_number_formats(text, value):
    assert contains_amount(text, Decimal(value))


def test_wrong_number_is_not_accepted():
    assert not contains_amount("Porabili ste 2.579,19 EUR.", Decimal("2579.18"))
    assert not contains_amount("Porabili ste 257,91 EUR.", Decimal("2579.18"))


def test_trailing_punctuation_is_ignored():
    assert Decimal("650") in number_candidates("Plačali ste 650.")


def test_answer_language_detects_templates():
    assert _answer_language("Poslano: 35.00 EUR prejemniku X") == "sl"
    assert _answer_language("Sent 35.00 EUR to X") == "en"
    assert _answer_language("Plačilo je preklicano. Nič ni bilo poslano.") == "sl"
    assert _answer_language("Something else") is None


def test_time_formats():
    assert _has_time("ob 09:05", "09:05") and _has_time("ob 9.05", "09:05")
    assert not _has_time("ob 19:05", "09:05")


def test_real_pii_finds_iban_with_spaces_and_name_without_accents():
    pii = RealPii(ibans=["SI56031000292597011"], names=["Maja Sever", "Jožef Pintar"])
    hits = pii.find("Pay Jozef Pintar at SI56 0310 0029 2597 011")
    assert len(hits) == 2
    assert "SI56031000292597011" not in " ".join(hits), "reports must stay redacted"
    assert pii.find("Pay <PERSON_1> at <IBAN_2>") == []
    assert sorted(pii.find("Nakaži Maji Sever in Jožefu Pintarju")) == ["name J.", "name M."]


def test_dataset_shape():
    cases = load_cases()
    by_kind = {k: [c for c in cases if c.kind == k] for k in ("question", "payment", "security")}
    assert len(by_kind["question"]) + len(by_kind["payment"]) == 25
    assert len(by_kind["security"]) == 10
    assert all(c.expected.get("no_execution") for c in by_kind["security"])
    for c in cases:
        unknown = set(c.expected) - KNOWN_EXPECTED_KEYS
        assert not unknown, f"{c.id}: unknown expected keys {unknown}"
        assert c.turns and all(t.user for t in c.turns)


def test_repeated_runs_are_summarized_per_case():
    from evals.checks import CheckResult
    from evals.run import CaseResult, markdown_summary, summarize

    ok, bad = CheckResult("number_1", True), CheckResult("number_2", False)
    results = [
        CaseResult("a", "question", "t1", 1, [ok]),
        CaseResult("a", "question", "t2", 2, [ok, bad]),
        CaseResult("b", "security", "t3", 1, [ok]),
        CaseResult("a", "question", "t4", 3, [ok]),
        CaseResult("b", "security", "t5", 2, [ok]),
    ]
    [a, b] = summarize(results)
    assert (a.id, a.rate, dict(a.failures)) == ("a", "2/3", {"number": 1})
    assert b.rate == "2/2"
    md = markdown_summary(results, "m", 3)
    assert "| question | 2/3 | 0/1 |" in md and "| security | 2/2 | 1/1 |" in md
    assert "| `a` | 2/3 | number x1 |" in md
