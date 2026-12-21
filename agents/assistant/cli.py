"""Interactive terminal chat with human-in-the-loop payment approval.

    uv run banka-assistant [--thread THREAD_ID]

Approval is given here, by the person at the keyboard, and sent to the graph as
`Command(resume=ApprovalDecision)`. Nothing the model writes can approve a payment.
"""

import argparse
import asyncio
import logging
import uuid
from decimal import Decimal, InvalidOperation

from langgraph.types import Command
from pydantic import ValidationError

from agents.assistant.runtime import assistant_runtime
from agents.assistant.state import ApprovalDecision
from shared.iban import format_iban
from shared.llm import describe_provider_error


def render_card(card: dict, note: str | None) -> str:
    payee = card["to_name"] or "UNKNOWN PAYEE (not in your payment history)"
    lines = [
        "",
        "+-- Payment awaiting your approval " + "-" * 26,
        f"|  From:      {card['from_account_name']} ({format_iban(card['from_iban'])})",
        f"|  To:        {payee}",
        f"|  IBAN:      {format_iban(card['to_iban'])}",
        f"|  Amount:    {card['amount']} {card['currency']}",
        f"|  Purpose:   {card['purpose']}",
        "+" + "-" * 60,
    ]
    if note:
        lines.insert(1, f"   Note: {note}")
    return "\n".join(lines)


def ask_decision(card: dict) -> ApprovalDecision:
    base = {"draft_id": card["id"], "version": card["version"]}
    while True:
        choice = input("[a]pprove, [r]eject or [e]dit? ").strip().lower()
        if choice in {"a", "approve"}:
            return ApprovalDecision(action="approve", **base)
        if choice in {"r", "reject"}:
            return ApprovalDecision(action="reject", **base)
        if choice in {"e", "edit"}:
            edits: dict = {}
            amount = input(f"  Amount [{card['amount']}]: ").strip()
            purpose = input(f"  Purpose [{card['purpose']}]: ").strip()
            iban = input(f"  IBAN [{format_iban(card['to_iban'])}]: ").strip()
            try:
                if amount:
                    edits["amount"] = Decimal(amount.replace(",", "."))
            except InvalidOperation:
                print("  Not a valid amount.")
                continue
            if purpose:
                edits["purpose"] = purpose
            if iban:
                edits["to_iban"] = iban
            try:
                return ApprovalDecision(action="edit", **base, **edits)
            except ValidationError:
                print("  Nothing changed.")


async def chat(thread_id: str) -> None:
    config = {"configurable": {"thread_id": thread_id}}
    async with assistant_runtime() as rt:
        print(f"banka assistant (thread {thread_id}). Ctrl-D to quit.")
        while True:
            try:
                text = input("\nyou> ").strip()
            except EOFError:
                print()
                return
            if not text:
                continue
            try:
                out = await rt.graph.ainvoke({"user_input": text}, config, version="v2")
                while out.interrupts:
                    payload = out.interrupts[0].value
                    print(render_card(payload["draft"], payload.get("note")))
                    decision = ask_decision(payload["draft"])
                    out = await rt.graph.ainvoke(
                        Command(resume=decision.model_dump(mode="json")), config, version="v2"
                    )
            except Exception as exc:
                reason = describe_provider_error(exc)
                if reason is None:
                    raise
                # State is checkpointed, so the conversation can simply continue.
                print(f"\nassistant> Sorry, {reason}.")
                continue
            print(f"\nassistant> {out.value.get('final_answer') or ''}")


def main() -> None:
    parser = argparse.ArgumentParser(description="banka assistant CLI")
    parser.add_argument("--thread", default=None, help="resume an existing conversation")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(chat(args.thread or str(uuid.uuid4())))


if __name__ == "__main__":
    main()
