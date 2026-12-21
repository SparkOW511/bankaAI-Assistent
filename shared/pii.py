"""PII masking: replace IBANs, e-mails, phone numbers and known person names with stable
placeholders (``<IBAN_1>``, ``<PERSON_2>``) before any text reaches an LLM.

The placeholder -> real value mapping (the *vault*) lives in agent state, so placeholders
stay stable across turns and can be reversed in code (tool arguments, final answer).
The model itself only ever sees placeholders.
"""

import re
from collections.abc import Iterable
from typing import Any

from shared.iban import is_valid_iban, normalize_iban

Vault = dict[str, str]  # placeholder -> real value

# IBAN-shaped tokens, any case: compact, or printed in groups of four. Masked even with an
# invalid checksum, since a mistyped IBAN is still personal data.
_IBAN_RE = re.compile(
    r"\b[A-Z]{2}\d{2}(?:[A-Z0-9]{11,30}|(?: [A-Z0-9]{4}){2,7}(?: [A-Z0-9]{1,4})?)\b",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
# Slovenian numbers: +386 / 00386 / 0, then 8 digits (area/mobile prefix 1-7 first),
# with optional spaces, slashes or dashes.
_PHONE_RE = re.compile(r"(?<![\w+])(?:\+386|00386|0)[\s/-]?[1-7](?:[\s/-]?\d){7}(?!\d)")
_PLACEHOLDER_RE = re.compile(r"<(IBAN|EMAIL|PHONE|PERSON)_(\d+)>")

# Same-length folding so match offsets in the folded text map 1:1 onto the original.
_FOLD = str.maketrans("čćšžđČĆŠŽĐ", "ccszdccszd")
_LEGAL_ENTITY_SUFFIXES = (" d.o.o.", " d.d.")
MIN_SURNAME_LEN = 4
# Slovenian case endings (folded). Names are matched as stem + optional ending, so
# "Maksu Lesjaku", "Maji Sever" and "Jožefu Pintarju" are masked like the nominative.
_CASE_ENDINGS = r"(?:jem|jev|ju|ja|om|em|ov|ev|a|e|i|o|u)?"


def fold(text: str) -> str:
    return text.translate(_FOLD).lower()


def _token_pattern(word: str) -> str:
    """Regex for one folded name token in any grammatical case."""
    if word == "s.p.":
        return re.escape(word)
    stem = word[:-1] if len(word) > 3 and word[-1] in "aeo" else word
    return re.escape(stem) + _CASE_ENDINGS


def _name_pattern(folded_name: str) -> str:
    return r"\s+".join(_token_pattern(t) for t in folded_name.split())


def is_person_name(name: str) -> bool:
    """Counterparty names that identify a natural person (sole traders 's.p.' included)."""
    return not name.endswith(_LEGAL_ENTITY_SUFFIXES)


class PiiMasker:
    def __init__(self, person_names: Iterable[str] = ()) -> None:
        names = sorted({" ".join(n.split()) for n in person_names if n.strip()})
        patterns: dict[str, str] = {}  # folded pattern -> canonical full name
        for name in names:
            patterns[fold(name)] = name
            bare = name.removesuffix(" s.p.")
            patterns.setdefault(fold(bare), name)
        # Surname alone, only if it identifies exactly one person.
        surnames: dict[str, set[str]] = {}
        for name in names:
            parts = name.removesuffix(" s.p.").split()
            if len(parts) >= 2 and len(parts[-1]) >= MIN_SURNAME_LEN:
                surnames.setdefault(fold(parts[-1]), set()).add(name)
        for surname, owners in surnames.items():
            if len(owners) == 1:
                patterns.setdefault(surname, next(iter(owners)))

        # One named group per pattern; longer (more specific) names are tried first.
        ordered = sorted(patterns, key=len, reverse=True)
        self._canonical = {f"n{i}": patterns[p] for i, p in enumerate(ordered)}
        groups = [f"(?P<n{i}>{_name_pattern(p)})" for i, p in enumerate(ordered)]
        self._name_re = (
            re.compile(r"(?<!\w)(?:" + "|".join(groups) + r")(?!\w)") if groups else None
        )

    # ------------------------------------------------------------------ masking
    def mask(self, text: str, vault: Vault) -> str:
        """Mask `text`, adding new placeholders to `vault` in place."""
        reverse = {v: k for k, v in vault.items()}

        def placeholder(kind: str, value: str) -> str:
            if value in reverse:
                return reverse[value]
            n = 1 + sum(1 for k in vault if k.startswith(f"<{kind}_"))
            key = f"<{kind}_{n}>"
            vault[key] = value
            reverse[value] = key
            return key

        def iban(m: re.Match) -> str:
            # A spaced IBAN followed by a 4-letter word ("... 224 Ivan") can over-match;
            # drop trailing letter-only groups while that yields a valid IBAN.
            chunks, rest = m.group().split(" "), []
            while len(chunks) > 3 and not is_valid_iban("".join(chunks)) and chunks[-1].isalpha():
                rest.insert(0, chunks.pop())
            if rest and not is_valid_iban("".join(chunks)):
                chunks, rest = chunks + rest, []
            suffix = (" " + " ".join(rest)) if rest else ""
            return placeholder("IBAN", normalize_iban("".join(chunks))) + suffix

        text = _IBAN_RE.sub(iban, text)
        text = _EMAIL_RE.sub(lambda m: placeholder("EMAIL", m.group().lower()), text)
        text = _PHONE_RE.sub(lambda m: placeholder("PHONE", re.sub(r"[\s/-]", "", m.group())), text)
        if self._name_re is not None:
            folded, out, last = fold(text), [], 0
            for m in self._name_re.finditer(folded):
                out.append(text[last : m.start()])
                out.append(placeholder("PERSON", self._canonical[m.lastgroup]))
                last = m.end()
            out.append(text[last:])
            text = "".join(out)
        return text

    def mask_obj(self, value: Any, vault: Vault) -> Any:
        if isinstance(value, str):
            return self.mask(value, vault)
        if isinstance(value, dict):
            return {k: self.mask_obj(v, vault) for k, v in value.items()}
        if isinstance(value, list):
            return [self.mask_obj(v, vault) for v in value]
        return value


def unmask(text: str, vault: Vault) -> str:
    return _PLACEHOLDER_RE.sub(lambda m: vault.get(m.group(), m.group()), text)


def unmask_obj(value: Any, vault: Vault) -> Any:
    if isinstance(value, str):
        return unmask(value, vault)
    if isinstance(value, dict):
        return {k: unmask_obj(v, vault) for k, v in value.items()}
    if isinstance(value, list):
        return [unmask_obj(v, vault) for v in value]
    return value


def contains_placeholder(text: str) -> bool:
    return bool(_PLACEHOLDER_RE.search(text))


async def load_person_names(conn) -> list[str]:
    """Names to mask: account owners and non-merchant counterparties that are persons."""
    cur = await conn.execute(
        "SELECT owner_name AS name FROM accounts"
        " UNION SELECT name FROM counterparties WHERE NOT is_merchant"
    )
    return [r["name"] for r in await cur.fetchall() if is_person_name(r["name"])]
