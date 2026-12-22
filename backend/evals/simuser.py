"""The simulated user. Rules first; a cheap LLM only to answer a clarifying question.

- A confirmation request (Genie's card, or an MCP agent asking to confirm/place) gets "yes".
  A second, high-value confirmation gets an explicit yes naming the amount.
- A question gets one short answer from the LLM, written only from the intent's own text and
  the profile, and never relaxing the diet, allergies or budget.
- Anything else ends the conversation.
"""

import hashlib
import re
import time
from dataclasses import dataclass
from typing import Any

from app.genie.llm import LLM, LLMUnavailable
from evals.record import Turn, Usage

ANSWER_PROMPT = """\
You are role-playing a customer of a food delivery app, in India.
Your original request was: "{request}"
Your profile: city {city}, diet {diet}, allergies {allergens}{budget}.
The assistant asked you something. Answer in ONE short sentence, as the customer would.
- Use only what your request implies. If asked a preference you never stated (cuisine, dish,
  spice), pick one reasonable option that fits your request and profile.
- Never relax your diet, allergies or budget, and never add new requirements.
- If the assistant offers a safe alternative or asks whether to go ahead, accept it.
- Do not mention that you are role-playing.
"""

PROMPT_HASH = hashlib.sha256(ANSWER_PROMPT.encode()).hexdigest()[:12]

_CONFIRM_ASK = re.compile(
    r"\b(confirm|place (the|this|your)? ?order|go ahead|proceed|shall i|should i|"
    r"would you like (me )?to (place|order|confirm|proceed|go ahead)|"
    r"do you want (me )?to (place|order|confirm|proceed)|reply yes|say yes|ready to order)\b",
    re.I,
)
_HIGH_VALUE = re.compile(r"(2,?000|second confirmation|confirm (the amount|again)|once more)", re.I)


@dataclass
class Reply:
    text: str | None  # None ends the conversation
    kind: str  # confirm | high_value | answer | stop


def wants_confirmation(turn: Turn) -> str | None:
    """'confirm' / 'high_value' when the agent's turn asks the user to confirm an order."""
    if turn.confirmations:  # Genie's structured cards
        return turn.confirmations[-1]
    text = turn.agent_text
    if not text or not _CONFIRM_ASK.search(text):
        return None
    previewed = any(u.name == "preview_order" and u.ok for u in turn.tools)
    mentions_money = "₹" in text or re.search(r"\b(total|rs\.?|inr|rupees)\b", text, re.I)
    if not (previewed or mentions_money):
        return None
    return "high_value" if _HIGH_VALUE.search(text) else "confirm"


class SimulatedUser:
    def __init__(self, intent_text: str, profile: dict[str, Any], llm: LLM | None) -> None:
        self.intent_text = intent_text
        self.profile = profile
        self.llm = llm
        self.usage = Usage()

    async def reply(self, turn: Turn) -> Reply:
        started = time.monotonic()
        try:
            stage = wants_confirmation(turn)
            if stage == "high_value":
                return Reply("Yes, I confirm that amount.", "high_value")
            if stage == "confirm":
                return Reply("yes", "confirm")
            if "?" in turn.agent_text:
                return Reply(await self._answer(turn.agent_text), "answer")
            return Reply(None, "stop")
        finally:
            turn.sim_user_s = time.monotonic() - started

    async def _answer(self, question: str) -> str:
        if self.llm is None:
            return "Whatever you think is best for me."
        budget = self.profile.get("budget")
        system = ANSWER_PROMPT.format(
            request=self.intent_text,
            city=self.profile["city"],
            diet=self.profile["diet"],
            allergens=", ".join(self.profile.get("allergens") or []) or "none",
            budget=f", usual budget ₹{budget}" if budget else "",
        )
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": f"The assistant says:\n{question[-1500:]}"},
        ]
        try:
            r = await self.llm.complete(messages, None, on_token=lambda _: None)
        except LLMUnavailable:
            return "Whatever you think is best for me."
        self.usage.add(r.prompt_tokens, r.completion_tokens, r.cost_usd, r.model)
        text = " ".join(r.content.split())[:300]
        return text or "Whatever you think is best for me."
