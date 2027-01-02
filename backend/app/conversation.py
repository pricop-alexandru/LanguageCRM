"""In-memory conversation state kept between chat messages.

Each conversation remembers the client the user identified as and, while the
chatbot is asking for missing details, the partially specified request.
State lives only in process memory (never in the database), so an incomplete
order can never be persisted. Conversations expire after an idle TTL.
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import threading
import time
from typing import Any, Literal
import uuid

from app.schemas import ExtractedEntities, ParserSource
from app.stock_offer import StockOffer

PendingIntent = Literal["order", "stock_query", "add_client"]

DEFAULT_TTL_SECONDS = 15 * 60
DEFAULT_MAX_ENTRIES = 10_000


@dataclass
class PendingRequest:
    """A partially specified request waiting for the user to supply missing slots."""

    intent: PendingIntent
    entities: ExtractedEntities = field(default_factory=ExtractedEntities)
    confidence: float = 1.0
    source: ParserSource = "fallback"
    attempts: int = 0
    # Set when the server itself asked the question (the client of an accepted stock
    # offer, or which product to order): the answer is handled by the deterministic
    # flow, not by the LLM agent.
    server_led: bool = False
    # Products suggested for a generic order ("5 laptops"), all with enough stock.
    choices: tuple[str, ...] = ()
    # The generic product name the user asked for ("laptops").
    product_query: str | None = None


@dataclass
class ConversationState:
    """Everything remembered about one conversation."""

    client: str | None = None
    pending: PendingRequest | None = None
    pending_auth_role: Literal["operator", "manager"] | None = None
    pending_auth_attempts: int = 0
    locale: str | None = None
    # Agent chat history, stored with contact details masked (US-20).
    messages: list[dict[str, Any]] = field(default_factory=list)
    # Contact placeholders ("[phone_1]") and the real values they stand for (US-20).
    contact_vault: dict[str, str] = field(default_factory=dict)
    # Alternatives offered after an order failed for insufficient stock (US-13).
    stock_offer: StockOffer | None = None
    # Safety filter (US-21): times of recently blocked messages, the end of a cooldown
    # pause, and recent normalized prompts used to spot repeated messages.
    blocked_at: list[float] = field(default_factory=list)
    paused_until: float | None = None
    recent_prompts: list[tuple[str, float]] = field(default_factory=list)
    updated_at: float = 0.0

    @property
    def is_empty(self) -> bool:
        return (
            self.client is None
            and self.pending is None
            and self.pending_auth_role is None
            and self.stock_offer is None
            and not self.messages
            and not self.blocked_at
            and self.paused_until is None
            and not self.recent_prompts
        )


class ConversationStore:
    """Thread-safe, TTL-bound store of conversation state keyed by conversation id."""

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        max_entries: int = DEFAULT_MAX_ENTRIES,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._max_entries = max_entries
        self._clock = clock
        self._lock = threading.Lock()
        self._items: dict[str, ConversationState] = {}

    def now(self) -> float:
        """Current time on the store's clock, used for time windows in a conversation."""
        return self._clock()

    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex

    def _evict_expired(self, now: float) -> None:
        expired = [
            cid for cid, item in self._items.items() if now - item.updated_at > self._ttl_seconds
        ]
        for cid in expired:
            del self._items[cid]

    def get(self, conversation_id: str | None) -> ConversationState | None:
        """Return a copy of the conversation state, or None if missing/expired."""
        if not conversation_id:
            return None
        with self._lock:
            self._evict_expired(self._clock())
            return _copy(self._items.get(conversation_id))

    def save(self, conversation_id: str, state: ConversationState) -> None:
        """Store the state; an empty state removes the conversation instead."""
        with self._lock:
            now = self._clock()
            self._evict_expired(now)
            if state.is_empty:
                self._items.pop(conversation_id, None)
                return
            state.updated_at = now
            self._items[conversation_id] = _copy(state)
            if len(self._items) > self._max_entries:
                oldest = min(self._items, key=lambda cid: self._items[cid].updated_at)
                del self._items[oldest]

    def clear(self, conversation_id: str | None) -> None:
        if not conversation_id:
            return
        with self._lock:
            self._items.pop(conversation_id, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


def _copy(state: ConversationState | None) -> ConversationState | None:
    """Return a detached copy so callers cannot mutate stored state in place."""
    if state is None:
        return None
    pending = state.pending
    if pending is not None:
        pending = replace(pending, entities=pending.entities.model_copy())
    return replace(
        state,
        pending=pending,
        messages=[dict(m) for m in state.messages],
        contact_vault=dict(state.contact_vault),
        blocked_at=list(state.blocked_at),
        recent_prompts=list(state.recent_prompts),
    )


conversation_store = ConversationStore()


def get_conversation_store() -> ConversationStore:
    """FastAPI dependency returning the process-wide conversation store."""
    return conversation_store
