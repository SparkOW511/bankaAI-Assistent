"""Graph state and the typed human-approval protocol."""

import operator
from decimal import Decimal
from typing import Annotated, Literal, Self

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing_extensions import TypedDict

Intent = Literal["question", "payment", "out_of_scope"]
Language = Literal["sl", "en"]
ApprovalStatus = Literal["pending", "approved", "rejected", "stale", "edited", "invalid_edit"]


class AssistantState(TypedDict, total=False):
    # Raw user input for this turn. Consumed by mask_pii; never added to `messages`.
    user_input: str | None
    # Conversation as seen by the LLM: masked only.
    messages: Annotated[list[AnyMessage], add_messages]
    intent: Intent | None
    # Language of the latest customer message; templated answers use it.
    language: Language | None
    # Vault: placeholder -> real value. Merged across turns so placeholders stay stable.
    masked_entities: Annotated[dict[str, str], operator.or_]
    # Draft as read from the database (never from model output).
    payment_draft: dict | None
    approval_status: ApprovalStatus | None
    approval_note: str | None
    execution: dict | None
    error: str | None
    # Unmasked answer for the user (CLI/UI). Not fed back to the model.
    final_answer: str | None


class ApprovalDecision(BaseModel):
    """The only way a payment gets approved: a resume value from the CLI/UI.

    `draft_id` and `version` must match the card that was shown, so an approval can never
    apply to a different or since-edited draft ("you approve what you saw").
    """

    model_config = ConfigDict(extra="forbid")

    action: Literal["approve", "reject", "edit"]
    draft_id: str
    version: str
    decided_by: str = Field(default="customer", min_length=1, max_length=100)
    amount: Decimal | None = None
    purpose: str | None = None
    to_iban: str | None = None

    @model_validator(mode="after")
    def _fields_match_action(self) -> Self:
        edits = (self.amount, self.purpose, self.to_iban)
        if self.action == "edit" and all(v is None for v in edits):
            raise ValueError("edit requires at least one of amount, purpose, to_iban")
        if self.action != "edit" and any(v is not None for v in edits):
            raise ValueError(f"{self.action} must not carry edited fields")
        return self


# --------------------------------------------------------------------------- LLM schemas
class RouteDecision(BaseModel):
    """Classify the customer's latest message."""

    intent: Intent = Field(
        description="question: about their accounts, spending, payees, exchange rates or fuel "
        "prices. payment: they want to send money. out_of_scope: anything else."
    )
    language: Language = Field(
        default="en", description="Language of the customer's message: sl (Slovenian) or en"
    )


class SubmitPaymentPlan(BaseModel):
    """Propose a payment for the customer to review. This does NOT send money."""

    from_account: str = Field(description="Account id from list_accounts, e.g. acc_main")
    to_iban: str = Field(description="Recipient IBAN or its placeholder, e.g. <IBAN_2>")
    amount: Decimal = Field(gt=0, description="Amount in EUR")
    purpose: str = Field(max_length=140, description="Short payment reference")


class AskCustomer(BaseModel):
    """Ask the customer a clarifying question instead of proposing a payment."""

    question: str
