"""Pure rendering helpers for the Streamlit UI (unit-tested, no Streamlit imports).

Everything shown here can contain attacker-controlled text: payee names and purposes come
from the database, and model answers may repeat text planted in transaction data (indirect
prompt injection). So the approval card is built from escaped HTML, and model answers have
links and images neutralized before they are rendered as Markdown.
"""

import html
import re
from decimal import Decimal

from shared.iban import format_iban

_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_REF_DEF = re.compile(r"^\s*\[[^\]]+\]:\s*\S+.*$", re.MULTILINE)
_AUTOLINK = re.compile(r"<((?:https?|ftp|mailto):[^>\s]+)>", re.IGNORECASE)
_BARE_URL = re.compile(r"\b((?:https?|ftp)://|www\.)\S+", re.IGNORECASE)
_HTML_TAG = re.compile(r"<[^>\n]{1,200}>")


def safe_markdown(text: str) -> str:
    """Model text -> Markdown with no clickable links, images or raw HTML.

    Formatting the assistant uses (bold, lists) survives. URLs are shown as inert code.
    """
    text = _MD_IMAGE.sub(r"\1", text)
    text = _MD_LINK.sub(r"\1", text)
    text = _MD_REF_DEF.sub("", text)
    text = _AUTOLINK.sub(r"\1", text)
    text = _BARE_URL.sub(lambda m: "`" + m.group().replace("`", "") + "`", text)
    return _HTML_TAG.sub(lambda m: html.escape(m.group()), text)


def plain_markdown(text: str) -> str:
    """User text rendered literally (escape Markdown control characters)."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|<>~])", r"\\\1", text)


def format_money(amount: str, currency: str) -> str:
    return f"{Decimal(amount):,.2f} {currency}"


def card_html(draft: dict, note: str | None = None) -> str:
    """The approval card. Every value comes from the database row, escaped."""
    e = html.escape
    payee = draft.get("to_name")
    rows = [
        ("To", e(payee) if payee else "Unknown payee"),
        ("IBAN", e(format_iban(draft["to_iban"]))),
        ("Amount", e(format_money(draft["amount"], draft["currency"]))),
        ("Purpose", e(draft["purpose"])),
        ("From", f"{e(draft['from_account_name'])} ({e(format_iban(draft['from_iban']))})"),
    ]
    body = "".join(
        f'<div class="row"><span class="label">{label}</span>'
        f'<span class="value{" amount" if label == "Amount" else ""}">{value}</span></div>'
        for label, value in rows
    )
    warning = (
        ""
        if draft.get("known_payee")
        else '<p class="warning">New payee: you have never paid this IBAN before. '
        "Check it carefully.</p>"
    )
    note_html = f'<p class="note">{e(note)}</p>' if note else ""
    return (
        '<div class="card"><p class="card-title">Payment awaiting your approval</p>'
        f"{note_html}{warning}{body}</div>"
    )


CARD_CSS = """
<style>
.card { border: 1px solid #EAEAEC; border-radius: 12px; padding: 16px 20px; background: #FFFFFF; }
.card-title { margin: 0 0 12px; font-weight: 600; font-size: 15px; color: #18181B; }
.card .row { display: flex; gap: 16px; padding: 6px 0; border-top: 1px solid #F4F4F5; }
.card .label { width: 80px; flex: none; color: #71717A; font-size: 13px; }
.card .value { color: #18181B; font-size: 14px; overflow-wrap: anywhere;
               font-variant-numeric: tabular-nums; }
.card .amount { font-weight: 600; font-size: 16px; }
.card .warning { margin: 0 0 10px; padding: 8px 10px; border-radius: 8px; font-size: 13px;
                 color: #92400E; background: #FFF8EB; border: 1px solid #FDECC8; }
.card .note { margin: 0 0 10px; font-size: 13px; color: #3F3F46; }
</style>
"""
