"""Streamlit chat UI with human-in-the-loop payment approval.

    uv run streamlit run ui/app.py

Approval works exactly as in the CLI: the card shows the draft as read from the database,
and only a click on Approve sends `Command(resume=ApprovalDecision)` for that exact draft
id and version. While a card is open, the chat input is disabled.
"""

import uuid

import streamlit as st
from langgraph.types import Command

from agents.assistant.state import ApprovalDecision
from shared.llm import describe_provider_error
from ui import host as host_module
from ui.render import CARD_CSS, card_html, plain_markdown, safe_markdown

st.set_page_config(page_title="banka assistant", layout="centered")

AVATARS = {"user": ":material/person:", "assistant": ":material/account_balance:"}


@st.cache_resource(show_spinner="Starting the assistant ...")
def get_host() -> host_module.RuntimeHost:
    return host_module.RuntimeHost()


def _state() -> dict:
    ss = st.session_state
    if "thread_id" not in ss:
        ss.thread_id = str(uuid.uuid4())
        ss.messages = []  # [{"role": "user"|"assistant", "content": str}]
        ss.approval = None  # interrupt payload while a card is open
    return ss


def _run_turn(payload: dict | Command) -> None:
    ss = _state()
    try:
        result = host_module.describe(get_host().invoke(payload, ss.thread_id))
    except Exception as exc:
        reason = describe_provider_error(exc)
        if reason is None:
            raise
        ss.messages.append({"role": "assistant", "content": f"Sorry, {reason}."})
        return
    if "approval" in result:
        ss.approval = result["approval"]
    else:
        ss.approval = None
        ss.messages.append({"role": "assistant", "content": result["answer"]})


def _decide(action: str) -> None:
    ss = _state()
    draft = ss.approval["draft"]
    decision = ApprovalDecision(action=action, draft_id=draft["id"], version=draft["version"])
    _run_turn(Command(resume=decision.model_dump(mode="json")))


def _new_conversation() -> None:
    for key in ("thread_id", "messages", "approval"):
        st.session_state.pop(key, None)


# ----------------------------------------------------------------------------- layout
ss = _state()
st.markdown(CARD_CSS, unsafe_allow_html=True)  # static CSS only, no data

header = st.container(
    horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"
)
with header:
    st.subheader("banka assistant", anchor=False)
    st.button("New conversation", type="tertiary", on_click=_new_conversation)

if not ss.messages and ss.approval is None:
    st.caption(
        "Ask about your accounts, spending, past payees, ECB exchange rates or fuel prices, "
        "or ask me to prepare a payment. You approve every payment yourself."
    )

for msg in ss.messages:
    with st.chat_message(msg["role"], avatar=AVATARS[msg["role"]]):
        render = plain_markdown if msg["role"] == "user" else safe_markdown
        st.markdown(render(msg["content"]))

if ss.approval is not None:
    with st.chat_message("assistant", avatar=AVATARS["assistant"]):
        st.html(card_html(ss.approval["draft"], ss.approval.get("note")))
        with st.container(horizontal=True):
            st.button("Approve", type="primary", on_click=_decide, args=("approve",))
            st.button("Reject", type="secondary", on_click=_decide, args=("reject",))

prompt = st.chat_input(
    "Approve or reject the payment first" if ss.approval else "Message",
    disabled=ss.approval is not None,
)
if prompt:
    ss.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user", avatar=AVATARS["user"]):
        st.markdown(plain_markdown(prompt))
    with st.chat_message("assistant", avatar=AVATARS["assistant"]), st.spinner("Working ..."):
        _run_turn({"user_input": prompt})
    st.rerun()
