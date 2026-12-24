"""Process-local render backends. No locks or registry lookups per frame."""
import asyncio
import importlib
import time
import weakref


class RenderRuntime:
    """One warmed backend generation. Retire after its last session stops."""

    def __init__(self, module, backend, assets, elapsed):
        self.module, self.backend, self.assets = module, backend, assets
        self.fps = 25 if backend == 'musetalk' else 50
        self.load_ms = elapsed
        self.sessions = 0
        self.retired = False

    @classmethod
    def load(cls, selector, avatar_id, *, importer=importlib.import_module):
        # Existing cloud profiles call engine50 "wav2lip" even on a DiT image.
        # The installed module declares its implementation, never infer it from a role.
        if selector not in ('wav2lip', 'dit-v2', 'musetalk'):
            raise ValueError('Unknown render backend')
        module = importer('musetalk_engine' if selector == 'musetalk' else 'engine50')
        backend = getattr(module, 'BACKEND_ID', 'musetalk' if selector == 'musetalk' else 'wav2lip')
        if backend != selector and (selector, backend) != ('wav2lip', 'dit-v2'):
            raise ValueError('Render backend unavailable in this deployment')
        started = time.perf_counter()
        assets = module.Assets()
        runtime = cls(module, backend, assets, round((time.perf_counter()-started)*1000, 1))
        try:
            runtime.validate(avatar_id)
        except Exception:
            runtime.retire()
            raise
        return runtime

    def validate(self, avatar_id):
        if self.retired or self.assets is None:
            raise RuntimeError('Retired renderer')
        if hasattr(self.assets, 'bundle'):
            if self.assets.bundle(avatar_id).avatar_id != avatar_id:
                raise ValueError('Unexpected avatar bundle')
        elif not avatar_id or avatar_id != getattr(self.assets, 'avatar_id', 'xiaolin'):
            raise ValueError('Unsupported single-avatar asset')

    def options(self, session_id, avatar_id):
        self.validate(avatar_id)
        if self.backend == 'dit-v2':
            return self.module.options(session_id, avatar_id=avatar_id)
        return self.module.options(session_id)

    def presenter(self, options, callback, avatar_id):
        self.validate(avatar_id)
        if getattr(options, 'avatar_id', avatar_id) != avatar_id and self.backend == 'dit-v2':
            raise ValueError('Unexpected presenter owner')
        presenter = self.module.Presenter(options, self.assets, callback)
        self.sessions += 1
        # The normal path releases after the render thread and both tracks stop.
        # A failed teardown keeps its owner alive until the presenter is gone.
        release = weakref.finalize(presenter, self._release)
        return presenter, release

    def _release(self):
        self.sessions -= 1
        if self.retired:
            self.retire()

    def retire(self):
        self.retired = True
        if self.sessions == 0 and self.assets is not None:
            assets, self.assets = self.assets, None
            close = getattr(assets, 'close', None)
            if callable(close):
                close()

    def summary(self):
        return dict(backend=self.backend, fps=self.fps, load_ms=self.load_ms,
                    active=self.sessions, retired=self.retired,
                    device=str(getattr(self.assets, 'device', 'unknown')))


class RenderLoader:
    """Serialize allocations even if the requesting coroutine is cancelled."""
    def __init__(self):
        self.lock = asyncio.Lock()

    async def prepare(self, selector, avatar_id):
        async with self.lock:
            pending = asyncio.create_task(asyncio.to_thread(RenderRuntime.load, selector, avatar_id))
            try:
                return await asyncio.shield(pending)
            except asyncio.CancelledError:
                # The underlying GPU load cannot be interrupted by cancelling its awaiter.
                try:
                    loaded = await pending
                except Exception:
                    pass
                else:
                    loaded.retire()
                raise
