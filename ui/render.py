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
    """'2345.75' -> '2.345,75 EUR' (Slovenian notation, as in the assistant's answers)."""
    text = f"{Decimal(amount):,.2f}".translate(str.maketrans(",.", ".,"))
    return f"{text} {currency}"


def card_html(draft: dict, note: str | None = None) -> str:
    """The approval card. Every value comes from the database row and is escaped."""
    e = html.escape
    payee = draft.get("to_name")
    rows = [
        ("Prejemnik", e(payee) if payee else "Neznan prejemnik", ""),
        ("IBAN", e(format_iban(draft["to_iban"])), " mono"),
        ("Namen", e(draft["purpose"]), ""),
        ("Z računa", f"{e(draft['from_account_name'])} "
                     f'<span class="mono">{e(format_iban(draft["from_iban"]))}</span>', ""),
    ]  # fmt: skip
    fields = "".join(
        f'<div class="field"><dt>{label}</dt><dd class="value{cls}">{value}</dd></div>'
        for label, value, cls in rows
    )
    warning = (
        ""
        if draft.get("known_payee")
        else '<p class="warning">Temu prejemniku še niste plačevali. Preverite IBAN.</p>'
    )
    note_html = f'<p class="note">{e(note)}</p>' if note else ""
    return (
        '<div class="card">'
        '<p class="card-label">Plačilo čaka na vašo potrditev</p>'
        f'<p class="amount">{e(format_money(draft["amount"], draft["currency"]))}</p>'
        f"{note_html}{warning}<dl>{fields}</dl></div>"
    )


# Tokens from the project design system (light, neutral, one indigo accent).
CARD_CSS = """
<style>
:root {
  --bg-app: #FFFFFF; --bg-subtle: #F4F4F5; --border: #EAEAEC; --border-strong: #E0E0E3;
  --text: #18181B; --text-2: #3F3F46; --text-3: #71717A; --accent: #5B5BF6;
  --high: #B45309; --high-bg: #FFF8EB; --high-bd: #FDECC8;
}
.card { background: var(--bg-app); border: 1px solid var(--border); border-radius: 12px;
        padding: 20px; }
.card-label { margin: 0; font-size: 13px; color: var(--text-3); }
.card .amount { margin: 4px 0 16px; font-size: 28px; line-height: 1.15; font-weight: 600;
                letter-spacing: -0.01em; color: var(--text);
                font-variant-numeric: tabular-nums; }
.card dl { margin: 0; padding: 0; }
.card .field { display: grid; grid-template-columns: 96px 1fr; gap: 16px; padding: 8px 0;
               border-top: 1px solid var(--border); }
.card dt { font-size: 12px; line-height: 20px; color: var(--text-3); }
.card dd { margin: 0; font-size: 14px; line-height: 20px; color: var(--text);
           overflow-wrap: anywhere; }
.card .mono, .card dd .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
                              font-size: 13px; color: var(--text-2);
                              font-variant-numeric: tabular-nums; }
.card dd.mono { color: var(--text); }
.card .warning { margin: 0 0 12px; padding: 8px 12px; border-radius: 8px; font-size: 13px;
                 color: var(--high); background: var(--high-bg);
                 border: 1px solid var(--high-bd); }
.card .note { margin: 0 0 12px; font-size: 13px; color: var(--text-2); }
/* One accent: indigo marks focus and links, nothing else. */
[data-testid="stChatInput"]:focus-within { border-color: var(--accent) !important;
                                           box-shadow: 0 0 0 1px var(--accent) !important; }
[data-testid="stBaseButton-tertiary"] p { color: var(--accent); }
</style>
"""
