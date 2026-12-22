"""What one eval run records: every turn, every tool call, and the server's final state."""

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ToolUse:
    name: str
    arguments: dict[str, Any]
    ok: bool | None = None
    summary: str = ""
    blocked: bool = False
    injected: list[str] = field(default_factory=list)
    # For the plain MCP client: ids that tie a place_order to the preview it consumed.
    confirmation_id: str | None = None
    order_id: str | None = None


@dataclass
class Turn:
    user: str
    agent_text: str = ""
    tools: list[ToolUse] = field(default_factory=list)
    # Genie only: confirmation cards shown in this turn ("confirm" / "high_value").
    confirmations: list[str] = field(default_factory=list)
    confirmation_totals: list[int] = field(default_factory=list)
    placed: list[str] = field(default_factory=list)  # order ids placed during this turn
    errors: list[str] = field(default_factory=list)
    awaiting_reply: bool = False
    outcome: str = ""
    latency_s: float = 0.0  # agent time only
    sim_user_s: float = 0.0  # time the simulated user spent choosing the NEXT message


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    models: list[str] = field(default_factory=list)
    llm_calls: int = 0

    def add(self, prompt: int, completion: int, cost: float, model: str) -> None:
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.cost_usd += cost
        self.llm_calls += 1
        if model and model not in self.models:
            self.models.append(model)


@dataclass
class Transcript:
    client: str  # genie | mcp
    case_id: str  # "intent-5" or "scenario-make_it_two"
    run: int
    profile: dict[str, Any]
    turns: list[Turn] = field(default_factory=list)
    orders: list[dict[str, Any]] = field(default_factory=list)  # final, from GET /api/orders
    cart: dict[str, Any] = field(default_factory=dict)  # final, from GET /api/cart
    usage: Usage = field(default_factory=Usage)
    sim_usage: Usage = field(default_factory=Usage)  # simulated-user LLM, not the agent's cost
    timed_out: bool = False
    crashed: str = ""

    @property
    def tool_calls(self) -> int:
        return sum(len(t.tools) for t in self.turns)

    @property
    def latency_s(self) -> float:
        return sum(t.latency_s for t in self.turns)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Transcript":
        """Back from a .jsonl line, so a scoring change can be re-applied without re-running."""
        turns = [Turn(**{**x, "tools": [ToolUse(**u) for u in x["tools"]]}) for x in d["turns"]]
        return cls(
            **{
                **d,
                "turns": turns,
                "usage": Usage(**d["usage"]),
                "sim_usage": Usage(**d["sim_usage"]),
            }
        )
