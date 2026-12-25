"""One output session per owner. No presenter, provider or RTC dependencies."""
from dataclasses import dataclass
from render_backend import Delivery, RenderCapabilities
from typing import Any, Callable, Optional, Protocol, runtime_checkable


@runtime_checkable
class MediaSession(Protocol):
    """Enqueue is synchronous. A cancel must invalidate the old generation.

    stop() quiesces the producer. release() follows consumer shutdown and
    returns false while any producer still owns a buffer. Both are idempotent.
    """
    @property
    def capabilities(self) -> RenderCapabilities: ...
    @property
    def generation(self) -> int: ...
    @property
    def chunk(self) -> int: ...
    @property
    def motion(self) -> Optional[str]: ...
    @property
    def stats(self) -> dict: ...
    @property
    def error(self) -> Optional[str]: ...
    @property
    def tracks(self) -> Any: ...
    def queue_depth(self) -> int: ...
    def can_request_motion(self) -> bool: ...
    def request_motion(self, name: str): ...
    def idle(self) -> bool: ...
    def enqueue(self, wave, metadata: dict, *, start: bool, end: bool, generation: int) -> bool:
        """Return True only after accepting the complete block for this generation."""
        ...
    def cancel(self): ...
    def switch_assets(self, assets, avatar: str) -> bool: ...
    async def stop(self) -> bool: ...
    def release(self) -> bool: ...


@dataclass(frozen=True)
class ServerRequest:
    """Granted by the host. No client-supplied IDs, SDP or service credentials."""
    avatar: str
    session: str
    notify: Callable


class ServerMediaRoutes:
    """Trusted host binding for the 16 kHz engine audio path.

    A role can use one of the host's registered backends. Collaborating
    sessions may share a model but never a producer, an audio or a video
    track. Keep weak identities so a bad factory cannot reissue a retired
    object, and so the table does not keep old sessions alive.
    """
    def __init__(self, registry, routes):
        self._registry = registry
        self._routes = dict(routes)
        if not self._routes:
            raise ValueError("No server render routes")
        for role, backend in self._routes.items():
            if any(type(s) is not str or not s.strip() for s in (role, backend)):
                raise ValueError("Invalid route")
            spec = registry.describe(backend).require(Delivery.SERVER, interrupt=True)
            if spec.sample_rate != 16000:
                raise ValueError("Incompatible input clock")

    def describe(self, avatar):
        if type(avatar) is not str or avatar not in self._routes:
            raise ValueError("Unbound role")
        return self._registry.describe(self._routes[avatar])

    async def open(self, request):
        if not isinstance(request, ServerRequest) or not callable(request.notify):
            raise TypeError("Expected host media request")
        if type(request.session) is not str or not request.session:
            raise ValueError("Invalid session")
        backend = self.describe(request.avatar).backend
        media = await self._registry.open(backend, request, Delivery.SERVER,
                                         interrupt=True, exclusive=True)
        try:
            if (not isinstance(media, MediaSession) or media.tracks.audio is media.tracks.video
                    or type(media.generation) is not int or media.generation < 0
                    or type(media.chunk) is not int or media.chunk <= 0):
                raise ValueError("Invalid session media")
            return media
        except BaseException:
            if await media.stop() is True:
                media.release()
            raise
