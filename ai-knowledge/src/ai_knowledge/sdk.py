import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from contextvars import ContextVar
from threading import Event
from time import monotonic

from .contracts import Rejected
from .knowledge import KnowledgeService
from .memory import MemoryService
from .ports import Audit, Models, Storage


class Workers:
    """Bound admission until the worker really finishes, even on cancellation."""
    def __init__(self, size=2):
        self.pool = ThreadPoolExecutor(max_workers=size, thread_name_prefix="knowledge")
        self.slots = asyncio.Semaphore(size)
        self.abort = ContextVar("abort", default=None)

    def check(self, ctx):
        ctx.check()
        stop = self.abort.get()
        if stop and stop.is_set():
            raise Rejected("cancelled")

    async def run(self, ctx, fn, *args):
        ctx.check()
        await self.slots.acquire()
        stop = Event()

        def call():
            self.abort.set(stop)
            self.check(ctx)
            return fn(*args)

        try:
            job = asyncio.get_running_loop().run_in_executor(self.pool, call)
        except BaseException:
            self.slots.release()
            raise

        def done(task):
            self.slots.release()
            if not task.cancelled():
                task.exception()

        job.add_done_callback(done)
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            stop.set()
            raise


class KnowledgeSDK:
    def __init__(self, store: Storage, models: Models, workers: Workers, audit: Audit | None = None):
        self.store, self.models, self.workers = store, models, workers
        self.audit = audit
        self.knowledge = KnowledgeService(self)
        self.memory = MemoryService(self)

    @classmethod
    def sqlite(cls, *, tenant, paths, shared_user, models, generation=None, changed=None, audit=None):
        from .adapters.sqlite import SQLiteStore
        workers = Workers()
        store = SQLiteStore(tenant, paths, shared_user, workers, generation, changed)
        return cls(store, models, workers, audit)

    @asynccontextmanager
    async def operation(self, ctx):
        self.store.validate(ctx)
        async with asyncio.timeout(ctx.deadline - monotonic()):
            yield

    async def log(self, ctx, event, **details):
        if self.audit:
            try:
                await self.workers.run(ctx, lambda: self.audit(ctx, event, **details))
            except Exception:
                ctx.metric("audit_failed", 1)

    async def close(self):
        await asyncio.to_thread(self.workers.pool.shutdown, wait=True, cancel_futures=True)
