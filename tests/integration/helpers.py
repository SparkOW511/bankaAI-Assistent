"""Shared helpers for the assistant graph and tracing tests."""

import re

from langgraph.types import Command

from shared.pii import fold
from tests.fakes import last_tool_json, placeholders_in_last_human, route, tool_call


def assert_no_pii(text: str, real_pii: dict, extra: tuple[str, ...] = ()) -> None:
    compact = re.sub(r"\s", "", text).upper()
    for iban in real_pii["ibans"]:
        assert iban not in compact, f"real IBAN {iban} leaked to the model"
    folded = fold(text)
    for name in real_pii["names"]:
        assert fold(name.removesuffix(" s.p.")) not in folded, f"name {name!r} leaked"
    for value in extra:
        assert value.lower() not in text.lower(), f"{value!r} leaked"


def decision(card: dict, action: str, **edits) -> Command:
    return Command(
        resume={"action": action, "draft_id": card["id"], "version": card["version"], **edits}
    )


async def start_payment(rt, llm, config, landlord, *, model_text="", amount="50"):
    """Drive the graph to the approval interrupt for a payment to the landlord."""

    def plan(messages):
        payee = last_tool_json(messages)["matches"][0]
        return tool_call(
            "SubmitPaymentPlan",
            content=model_text,
            from_account="acc_main",
            to_iban=payee["iban"],  # a placeholder such as <IBAN_1>
            amount=amount,
            purpose="Najemnina januar",
        )

    llm.script = [
        route("payment"),
        lambda m: tool_call("find_payee", name=placeholders_in_last_human(m, "PERSON")[0]),
        plan,
    ]
    return await rt.invoke(
        {"user_input": f"Nakaži {landlord['name']} 50 EUR za najemnino januar"},
        config["configurable"]["thread_id"],
    )
