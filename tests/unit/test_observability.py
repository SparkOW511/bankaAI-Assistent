"""The Langfuse mask function (last line of defence for PII in traces)."""

import json

from langchain_core.messages import HumanMessage

from shared.config import Settings
from shared.observability import TraceMask, Tracing, build_tracing
from shared.pii import PiiMasker


def test_mask_handles_nested_objects():
    mask = TraceMask(PiiMasker(["Ema Košir"]))
    data = {
        "messages": [HumanMessage("Plačaj Emi Košir na SI56 1910 0000 0123 438")],
        "n": 3,
        "nested": ("ema.kosir@example.com", None, {"phone": "041 123 456"}),
    }
    masked = json.dumps(mask(data=data), ensure_ascii=False)
    assert "Košir" not in masked and "SI56" not in masked
    assert "example.com" not in masked and "041" not in masked
    assert '"n": 3' in masked


def test_mask_keeps_distinct_values_distinct_within_one_payload():
    out = TraceMask()(data={"from": "SI56191000000123438", "to": "SI56263300012039086"})
    assert out["from"] != out["to"]


def test_mask_falls_back_to_string_for_unknown_objects():
    class Opaque:
        def __str__(self) -> str:
            return "IBAN SI56191000000123438"

    assert "SI56" not in TraceMask()(data=Opaque())


def test_tracing_is_a_noop_without_keys():
    tracing = build_tracing(Settings(langfuse_public_key=None, langfuse_secret_key=None))
    assert isinstance(tracing, Tracing) and not tracing.enabled
    with tracing.turn("thread", {"user_input": "x"}) as obs:
        obs.update(output="y")
