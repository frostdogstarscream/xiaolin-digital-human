"""Role-scoped business calls. Only the trusted host constructs bindings and ports."""
import asyncio
from dataclasses import dataclass
from time import monotonic, perf_counter
from uuid import uuid4

from ai_knowledge import CompletedTurn, RequestContext
from ai_knowledge.contracts import Rejected
from ai_knowledge.integrations.fay import FayReadAdapter


@dataclass(frozen=True, slots=True)
class Binding:
    tenant: str
    role: str
    visitor: str
    scope: str
    verified: bool
    grants: frozenset[str]
    version: int

    def __post_init__(self):
        if (any(not isinstance(k, str) or not k.strip() or ':' in k or len(k) > 96
                for k in (self.tenant, self.role, self.visitor, self.scope))
                or type(self.version) is not int or self.version < 1
                or type(self.verified) is not bool or type(self.grants) is not frozenset):
            raise ValueError("Invalid host binding")


@dataclass(frozen=True, slots=True)
class Policy:
    role: str
    name: str
    revision: int
    prompt: str
    fay_persona: bool = False
    fay_dialogue: bool = False
    fay_tools: bool = False


@dataclass(frozen=True, slots=True)
class Reply:
    turn: str
    role: str
    text: str
    speaker: str
    source: str
    references: tuple[str, ...]
    elapsed_ms: float


class Dialogue:
    """One answer owner, including when a provider fails. Never fall through.

    Reader implements the M3.1 search(ctx, text, rerank=...) protocol.
    Memory implements the SDK recall and remember_completed protocol.
    The host checks ownership on each use. Reply delivery is acknowledged
    separately so interrupted or superseded turns cannot become memory.
    """
    def __init__(self, binding, policy, reader, memory, local, fay, current):
        if binding.role != policy.role or not current(binding, policy):
            raise Rejected("forbidden")
        if (policy.fay_persona or policy.fay_dialogue or policy.fay_tools) and fay is None:
            raise Rejected("unavailable")
        self.binding, self.policy, self.current = binding, policy, current
        self.memory, self.search = memory, reader
        self.fay_reader = FayReadAdapter(reader, rerank=True)
        self.local, self.fay = local, fay
        self.session = uuid4().hex
        self.epoch, self.closed = 0, False
        self.pending = None

    def interrupt(self):
        self.epoch += 1
        self.pending = None

    def close(self):
        self.closed = True
        self.interrupt()

    def _context(self, turn, budget):
        b, p, epoch = self.binding, self.policy, self.epoch

        def cancelled():
            return self.closed or epoch != self.epoch or not self.current(b, p)

        return RequestContext(
            b.tenant, b.role, b.visitor, b.scope, self.session, turn, turn,
            "verified" if b.verified else "visitor", b.grants, monotonic() + budget,
            turn_id=turn, mode="fay_reader" if p.fay_dialogue else "standalone",
            revision=p.revision, epoch=epoch, policy_version=b.version, cancelled=cancelled)

    async def ask(self, text, *, tool=None, recall=False, budget=5.):
        if (not isinstance(text, str) or not 0 < len(text.strip()) <= 500 or '\x00' in text
                or (tool is not None and (not isinstance(tool, str) or not tool or recall))):
            raise ValueError("Invalid question")
        start = perf_counter()
        self.interrupt()
        ctx = self._context(uuid4().hex, budget)
        p = self.policy
        ctx.check(turn=True)
        try:
            async with asyncio.timeout(budget):
                if tool is not None:
                    ctx.check("tool:" + tool)
                    port = self.fay if p.fay_tools else self.local
                    result = await port.tool(ctx, tool, text)
                    ctx.check()
                    evidence, source = (), "tool"
                else:
                    if recall:
                        ctx.check("memory_read")
                        result = await self.memory.recall(ctx, text)
                    else:
                        if not (ctx.allows("knowledge_read") or ctx.allows("shared_read")):
                            raise Rejected("forbidden")
                        if p.fay_dialogue:
                            result = await self.fay_reader.lookup(ctx, text)
                        else:
                            result = await self.search.search(ctx, text, rerank=True)
                    ctx.check()
                    if result.trace_id != ctx.trace_id:
                        raise Rejected("cancelled")
                    if result.status not in ("ok", "empty", "no_match", "not_requested"):
                        raise Rejected(result.status)
                    evidence = tuple(result.evidence[:3]) if result.status == "ok" else ()
                    source = ("memory" if recall else "faq" if evidence and
                              result.coverage.get("route") == "faq" else "knowledge")
                    result = None
                prompt = await self.fay.persona(ctx) if p.fay_persona else p.prompt
                ctx.check()
                responder = self.fay if p.fay_dialogue else self.local
                answer = await responder.answer(ctx, prompt, text, source, evidence, result)
                ctx.check()
                if not isinstance(answer, str) or not answer.strip():
                    raise Rejected("unavailable")
        except TimeoutError:
            raise Rejected("timeout") from None
        reply = Reply(ctx.turn_id, p.role, answer, "fay" if p.fay_dialogue else "local",
                      source, tuple(e.chunk_id for e in evidence),
                      round((perf_counter() - start) * 1000, 3))
        self.pending = (reply, text)
        return reply

    async def delivered(self, reply):
        if self.pending is None or self.pending[0] is not reply:
            return "skipped"
        _, text = self.pending
        self.pending = None
        ctx = self._context(reply.turn, 5.)
        ctx.check(turn=True)
        if not ctx.allows("memory_write") or reply.source in ("tool", "memory"):
            return "skipped"
        status = await self.memory.remember_completed(
            ctx, CompletedTurn(text, reply.text, self.policy.name, True))
        ctx.check()
        return status
