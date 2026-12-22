from collections.abc import Callable
from math import isfinite
from dataclasses import dataclass, field
from time import monotonic


class Rejected(Exception):
    def __init__(self, status):
        super().__init__(status)
        self.status = status


@dataclass(frozen=True, slots=True)
class RequestContext:
    tenant_id: str
    avatar_id: str
    principal_id: str
    scope: str
    session_id: str
    request_id: str
    trace_id: str
    identity_kind: str
    grants: frozenset[str]
    deadline: float
    turn_id: str = ""
    mode: str = "standalone"
    revision: int = 0
    epoch: int = 0
    policy_version: int = 0
    validation: bool = False
    legacy_unscoped: bool = False
    cancelled: Callable[[], bool] = lambda: False
    metric: Callable[[str, float], None] = lambda key, value: None

    def check(self, grant=None, *, turn=False):
        if self.cancelled():
            raise Rejected("cancelled")
        if not isfinite(self.deadline) or monotonic() >= self.deadline:
            raise Rejected("timeout")
        if (self.validation or not self.session_id or not self.request_id or
                not self.principal_id or not self.scope or (turn and not self.turn_id)
                or self.identity_kind not in {"verified", "visitor", "manager"}
                or (grant and not self.allows(grant))):
            raise Rejected("forbidden")

    def allows(self, grant):
        return grant in self.grants and (self.identity_kind != "visitor" or grant == "shared_read")


@dataclass(frozen=True, slots=True)
class CompletedTurn:
    text: str
    answer: str
    avatar_name: str
    completed: bool
    welcome: bool = False
    leaked: bool = False


@dataclass(frozen=True, slots=True)
class CapabilitySnapshot:
    knowledge_read: str
    memory_read: str
    memory_write: bool
    generation: int


@dataclass(frozen=True, slots=True)
class Evidence:
    chunk_id: str
    title: str
    content: str
    score: float
    source: str | None = None
    page: int | None = None
    version: str | None = None


@dataclass(slots=True)
class RetrievalResult:
    trace_id: str
    status: str = "unavailable"
    evidence: list[Evidence] = field(default_factory=list)
    coverage: dict = field(default_factory=dict)
    cache_hit: bool = False
    elapsed_ms: float = 0
    embedding_calls: int = 0
    rerank_calls: int = 0
