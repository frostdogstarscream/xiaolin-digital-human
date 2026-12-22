"""Keep asyncpg socket callbacks, vector encoding and decoding off the media loop."""
import asyncio
from time import monotonic
from concurrent.futures import Future
from threading import Thread

from .postgres import PostgresKnowledge


class PostgresWorker:
    """Single-owner event loop for the pool, with cancellation propagated in both directions."""
    def __init__(self):
        self._ready = Future()
        self._closing = False
        self._thread = Thread(target=self._run,name="knowledge-db",daemon=True)

    def _run(self):
        with asyncio.Runner() as runner:
            loop = runner.get_loop()
            self._ready.set_result(loop)
            loop.run_forever()

    @classmethod
    async def connect(cls, **options):
        worker = cls()
        worker._thread.start()
        try:
            worker.loop = await asyncio.shield(asyncio.wrap_future(worker._ready))
            worker.db = await worker._call(PostgresKnowledge.connect(**options))
            return worker
        except BaseException:
            def stop(ready):
                ready.result().call_soon_threadsafe(ready.result().stop)
            worker._ready.add_done_callback(stop)
            await asyncio.to_thread(worker._thread.join)
            raise

    async def _call(self, coro):
        if self._closing:
            coro.close()
            raise RuntimeError("Postgres worker closed")
        future = asyncio.run_coroutine_threadsafe(coro,self.loop)
        return await asyncio.wrap_future(future)

    async def search_vector(self, ctx, space, vector, *, limit=6):
        result = await self._call(self.db.search_vector(ctx,space,tuple(vector),limit=limit))
        cancelled = ctx.cancelled()
        if cancelled or monotonic() >= ctx.deadline:
            result.status = "cancelled" if cancelled else "timeout"
            result.evidence.clear()
            result.coverage.clear()
        return result

    async def catalog(self,ctx):
        result = await self._call(self.db.catalog(ctx))
        ctx.check()
        return result

    async def close(self):
        if self._closing:
            return
        self._closing = True
        try:
            shutdown = asyncio.run_coroutine_threadsafe(self.db.close(),self.loop)
            await asyncio.wrap_future(shutdown)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            await asyncio.to_thread(self._thread.join)
