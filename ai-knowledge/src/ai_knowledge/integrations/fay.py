"""Read-only entry point for the process designated to retrieve evidence."""
import asyncio
from time import monotonic

from ..contracts import Rejected


class FayReadAdapter:
    def __init__(self, knowledge, *, rerank=False):
        self._search = knowledge.search
        self._rerank = rerank
        self._faq = getattr(knowledge, "match_faq", None)

    async def lookup(self, ctx, query):
        if ctx.mode != "fay_reader":
            raise Rejected("forbidden")
        if self._rerank:
            return await self._search(ctx, query, rerank=True)
        return await self._search(ctx, query)

    async def answer(self, ctx, text):
        """Only approved exact answers may bypass the cognitive engine."""
        if ctx.mode != "fay_reader":
            raise Rejected("forbidden")
        if self._faq is None:
            return None, None
        result = await self._faq(ctx, text)
        if result.status == "ok" and result.coverage.get("route") == "faq":
            ctx.check(turn=True)
            return result.evidence[0].content, "qa"
        return None, None

    async def tool(self, ctx, text):
        result = await self.lookup(ctx, text)
        ctx.check(turn=True)
        # Plain evidence only. Never execute CSV actions or ask a second retriever.
        return dict(status=result.status, matches=[
            dict(id=e.chunk_id, title=e.title, content=e.content, source=e.source,
                 page=e.page, version=e.version, score=e.score) for e in result.evidence
        ])


class FayQuestions:
    """Synchronous QAService.question hook for a Fay worker, never the media loop."""
    def __init__(self, reader, loop, resolve_context):
        self.reader, self.loop, self.resolve_context = reader, loop, resolve_context

    def question(self, query_type, text):
        if query_type != "qa" or not self.loop.is_running():
            return None, None
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            return None, None
        ctx = self.resolve_context()
        future = asyncio.run_coroutine_threadsafe(self.reader.answer(ctx, text), self.loop)
        try:
            answer = future.result(timeout=max(0, ctx.deadline-monotonic()))
            ctx.check(turn=True)
            return answer
        except (Rejected, TimeoutError):
            future.cancel()
            return None, None
