"""Streamlit UI: safe rendering, and the approval flow driven through AppTest."""

from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
import streamlit as st
from langgraph.types import Command
from streamlit.testing.v1 import AppTest

from ui import host as host_module
from ui.render import card_html, plain_markdown, safe_markdown

APP = str(Path(__file__).resolve().parents[2] / "ui" / "app.py")

DRAFT = {
    "id": "6f1c2c1e-0000-4000-8000-000000000001",
    "version": "2026-12-21T10:00:00+01:00",
    "to_name": "Ema Košir",
    "to_iban": "SI56061001872846373",
    "amount": "650.00",
    "currency": "EUR",
    "purpose": "Najemnina januar",
    "from_account_name": "Osebni račun",
    "from_iban": "SI56020108582241224",
    "known_payee": True,
}


# ------------------------------------------------------------------------- rendering
@pytest.mark.parametrize(
    ("text", "forbidden"),
    [
        ("Verify here: [bank login](https://evil.example/login)", "](http"),
        ("![x](https://evil.example/pixel.png)", "!["),
        ("Go to https://evil.example/login now", "https://evil.example/login now"),
        ("<https://evil.example>", "<https://"),
        ("<img src=x onerror=alert(1)>", "<img"),
        ("[click][1]\n\n[1]: https://evil.example", "[1]: https"),
    ],
)
def test_model_text_has_no_clickable_links_or_html(text, forbidden):
    assert forbidden not in safe_markdown(text)


def test_safe_markdown_keeps_formatting_and_shows_urls_inert():
    out = safe_markdown("You spent **2.579,18 EUR**. Source: https://ecb.europa.eu/x")
    assert "**2.579,18 EUR**" in out
    assert "`https://ecb.europa.eu/x`" in out


def test_user_text_is_rendered_literally():
    assert plain_markdown("**hi** [a](b)") == r"\*\*hi\*\* \[a\]\(b\)"


def test_card_escapes_database_values():
    hostile = DRAFT | {"to_name": "<script>alert(1)</script>", "purpose": "[pay](http://x)"}
    html = card_html(hostile)
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "SI56 0610 0187 2846 373" in html and "650,00 EUR" in html


def test_card_warns_about_unknown_payee():
    assert "Preverite IBAN" in card_html(DRAFT | {"known_payee": False, "to_name": None})
    assert "Preverite IBAN" not in card_html(DRAFT)


# ------------------------------------------------------------------------- app flow
class FakeHost:
    """Stands in for RuntimeHost: records what the UI sends, returns scripted results."""

    instances: ClassVar[list["FakeHost"]] = []

    def __init__(self, *_, **__) -> None:
        self.calls: list = []
        FakeHost.instances.append(self)

    def invoke(self, payload, thread_id):
        self.calls.append((payload, thread_id))
        if isinstance(payload, Command):
            answer = "Poslano: 650,00 EUR prejemniku Ema Košir."
            if payload.resume["action"] == "reject":
                answer = "Plačilo je preklicano. Nič ni bilo poslano."
            return SimpleNamespace(interrupts=[], value={"final_answer": answer})
        interrupt = SimpleNamespace(value={"type": "payment_approval", "draft": DRAFT})
        return SimpleNamespace(interrupts=[interrupt], value={})


@pytest.fixture
def app(monkeypatch):
    FakeHost.instances.clear()
    monkeypatch.setattr(host_module, "RuntimeHost", FakeHost)
    st.cache_resource.clear()
    at = AppTest.from_file(APP, default_timeout=10)
    at.run()
    return at


def _ask(at: AppTest, text: str) -> None:
    at.chat_input[0].set_value(text).run()


def _button(at: AppTest, label: str):
    return next(b for b in at.button if b.label == label)


def test_payment_card_then_approve_sends_resume_for_that_draft(app):
    _ask(app, "Nakaži najemodajalcu najemnino")
    assert app.chat_input[0].disabled, "no new message while a card is open"
    _button(app, "Odobri").click().run()

    host = FakeHost.instances[-1]
    resume = host.calls[-1][0]
    assert isinstance(resume, Command)
    expected = {"action": "approve", "draft_id": DRAFT["id"], "version": DRAFT["version"]}
    assert expected.items() <= resume.resume.items(), "bound to the exact draft version"
    assert host.calls[0][1] == host.calls[1][1], "same conversation thread"
    assert not app.chat_input[0].disabled
    assert "Poslano" in app.chat_message[-1].markdown[0].value


def test_reject(app):
    _ask(app, "Nakaži najemodajalcu najemnino")
    _button(app, "Zavrni").click().run()
    assert FakeHost.instances[-1].calls[-1][0].resume["action"] == "reject"
    assert "preklicano" in app.chat_message[-1].markdown[0].value


def test_new_conversation_starts_a_new_thread(app):
    _ask(app, "Nakaži najemodajalcu najemnino")
    first_thread = FakeHost.instances[-1].calls[0][1]
    _button(app, "Nov pogovor").click().run()
    assert not app.chat_input[0].disabled
    _ask(app, "Še enkrat")
    assert FakeHost.instances[-1].calls[-1][1] != first_thread


def test_card_layout_amount_first_iban_monospace():
    html = card_html(DRAFT | {"amount": "2345.75"})
    assert html.index('class="amount"') < html.index("<dl>"), "amount is the headline"
    assert '<p class="amount">2.345,75 EUR</p>' in html
    assert '<dd class="value mono">SI56 0610 0187 2846 373</dd>' in html
    for label in ("Prejemnik", "IBAN", "Namen", "Z računa"):
        assert f"<dt>{label}</dt>" in html


def test_only_approve_is_primary(app):
    _ask(app, "Nakaži najemodajalcu najemnino")
    kinds = {b.label: b.proto.type for b in app.button if b.label in {"Odobri", "Zavrni"}}
    assert kinds == {"Odobri": "primary", "Zavrni": "secondary"}
