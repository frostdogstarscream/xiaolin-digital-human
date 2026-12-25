"""Process-local render backends. No locks or registry lookups per frame."""
import asyncio
import importlib
import time
import weakref
from dataclasses import dataclass
from enum import Enum


class Delivery(str, Enum):
    SERVER = "engine_webrtc"
    LOCAL = "client_render"
    EXTERNAL = "backend_transport"


@dataclass(frozen=True)
class RenderCapabilities:
    """The advertised clock is independent of the observed browser cadence."""
    backend: str
    delivery: Delivery
    fps: int
    sample_rate: int
    can_cancel: bool
    resource_owner: str
    prewarm: bool
    actions: bool = False
    switchable: bool = False

    def __post_init__(self):
        if not self.backend or not isinstance(self.delivery, Delivery):
            raise ValueError("Unrecognized renderer or delivery mode")
        if (type(self.fps) is not int or not 1 <= self.fps <= 240 or
                type(self.sample_rate) is not int or not 8000 <= self.sample_rate <= 192000):
            raise ValueError("Invalid media clock")
        if not all(type(v) is bool for v in
                   (self.can_cancel, self.prewarm, self.actions, self.switchable)):
            raise ValueError("Capability flags must be booleans")
        owners = {Delivery.SERVER: ("runtime", "session"),
                  Delivery.LOCAL: ("client",),
                  Delivery.EXTERNAL: ("backend",)}
        if self.resource_owner not in owners[self.delivery]:
            raise ValueError("Ambiguous media ownership")

    def require(self, delivery, *, fps=None, interrupt=False, actions=False):
        if self.delivery is not delivery:
            raise ValueError("Unsupported output path")
        if fps is not None and fps != self.fps:
            raise ValueError("Unsupported frame rate")
        if interrupt and not self.can_cancel:
            raise ValueError("Renderer cannot cancel")
        if actions and not self.actions:
            raise ValueError("Renderer cannot play gestures")
        return self

    def sample_at(self, frame):
        # Compute each timestamp from its absolute index, including 30/60 Hz.
        if type(frame) is not int or frame < 0:
            raise ValueError("Invalid frame index")
        return frame * self.sample_rate // self.fps

    def summary(self):
        return dict(backend=self.backend, delivery=self.delivery.value, fps=self.fps,
                    sample_rate=self.sample_rate, can_cancel=self.can_cancel,
                    resource_owner=self.resource_owner, prewarm=self.prewarm,
                    actions=self.actions, switchable=self.switchable)


def live_capabilities(backend):
    if backend not in ("wav2lip", "dit-v2", "musetalk"):
        raise ValueError("Renderer must declare its capabilities")
    return RenderCapabilities(backend, Delivery.SERVER, 25 if backend == "musetalk" else 50,
                              16000, True, "runtime", True, True, backend == "dit-v2")


class RenderRegistry:
    """Only the host can register factories. Role data cannot import code."""
    def __init__(self):
        self._backends = {}
        self._issued = weakref.WeakValueDictionary()

    def register(self, spec, factory):
        if not isinstance(spec, RenderCapabilities) or not callable(factory):
            raise TypeError("Expected a render capability declaration and factory")
        if spec.backend in self._backends:
            raise ValueError("Duplicate renderer")
        self._backends[spec.backend] = (spec, factory)

    def describe(self, backend):
        if backend not in self._backends:
            raise ValueError("Unknown renderer")
        return self._backends[backend][0]

    def _reserve(self, media):
        # Only the registry owns the identity table. Different hosts using
        # the same plugin must not be allowed to issue each other's tracks.
        tracks = getattr(media, "tracks", None)
        items = (media, getattr(tracks, "audio", None), getattr(tracks, "video", None))
        items = [x for x in items if x is not None]
        if any(self._issued.get(id(x)) is x for x in items):
            return False
        for item in items:
            weakref.ref(item)
        for item in items:
            self._issued[id(item)] = item
        return True

    async def open(self, backend, owner, delivery, *, fps=None, interrupt=False, actions=False, exclusive=False):
        spec = self.describe(backend).require(delivery, fps=fps, interrupt=interrupt, actions=actions)
        if exclusive and delivery is not Delivery.SERVER:
            raise ValueError("Expected engine WebRTC")
        media = await self._backends[backend][1](owner)
        can_dispose = True
        try:
            if exclusive and not self._reserve(media):
                # Stopping a reused media object or shared track could tear
                # down another session. Deny this allocation without touching it.
                can_dispose = False
                raise ValueError("Session output already issued")
            if media.capabilities != spec:
                raise ValueError("Renderer differs from its registration")
            if delivery is Delivery.SERVER:
                tracks = media.tracks
                if (getattr(tracks, "audio", None) is None or
                        getattr(tracks, "video", None) is None):
                    raise ValueError("Missing server tracks")
            elif media.tracks is not None:
                raise ValueError("Unexpected engine tracks")
            return media
        except BaseException:
            if can_dispose and await media.stop() is True:
                media.release()
            raise


class RenderRuntime:
    """One warmed backend generation. Retire after its last session stops."""

    def __init__(self, module, backend, assets, elapsed):
        self.module, self.backend, self.assets = module, backend, assets
        self.capabilities = live_capabilities(backend)
        self.fps = self.capabilities.fps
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
                    active=self.sessions, retired=self.retired, capabilities=self.capabilities.summary(),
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
