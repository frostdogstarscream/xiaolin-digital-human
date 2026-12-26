"""Immutable ownership checks for the temporary B4.137 / E6k rehearsal."""
from types import SimpleNamespace


class StandbyBinding:
    """Capture a media owner and its two tracks before waiting for proof."""
    def __init__(self, owner):
        from rtc_transport import server_tracks

        self.gateway = owner.gateway
        self.routes = getattr(self.gateway, 'media_routes', None)
        self.policy = self.gateway.transport
        self.verified = getattr(self.policy, 'verified_release', False) is True
        state = self.gateway.settings.value
        self.role, self.revision = state.get('avatar_id'), state.get('revision')
        self.proof = owner.path_proof
        self.ws, self.pc = owner.ws, owner.pc
        self.performance = getattr(owner, 'performance', None)
        self.video_preparation = getattr(owner, 'video_preparation', None)
        self.source = owner.media
        self.spec = self.source.capabilities
        self.tracks = server_tracks(self.source)
        self.audio, self.video = self.tracks.audio, self.tracks.video
        if self.audio is self.video:
            raise ValueError('Distinct server tracks required')
        self.legacy = getattr(owner, 'player', None) is not None
        if self.legacy:
            self._capture_legacy(owner)

    def _capture_legacy(self, owner):
        # Only this adapter has mutable legacy probe setters. Keep original
        # references but never duplicate a renderer, queue, thread or buffer.
        from livetalking_media import LiveMedia
        if type(self.source) is not LiveMedia or owner.player is not self.tracks:
            raise ValueError('Ambiguous legacy media')
        self.presenter = owner.p
        self.release_render = owner.release_render
        self.exit_view = LiveMedia(self.presenter, self.release_render, capabilities=self.spec)
        self.exit_view.tracks = SimpleNamespace(
            audio=self.audio, video=self.video,
            _HumanPlayer__thread_quit=getattr(self.tracks, '_HumanPlayer__thread_quit', None),
            _HumanPlayer__thread=getattr(self.tracks, '_HumanPlayer__thread', None))

    def same_tracks(self, *, released=False):
        from rtc_transport import server_tracks
        if getattr(self.source, 'capabilities', None) is not self.spec:
            return False
        if released and not self.legacy and getattr(self.source, 'tracks', None) is None:
            return True  # successful release may discard both handles
        try:
            pair = server_tracks(self.source)
        except (AttributeError, ValueError):
            return False
        return (pair.audio is self.audio and pair.video is self.video
                and (not self.legacy or pair is self.tracks))

    def original_legacy(self):
        return (self.same_tracks() and self.presenter is self.source.presenter
                and self.release_render is self.source.release_render)

    def current(self, owner, *, released=False):
        if self.gateway is not owner.gateway or self.gateway.owner is not owner:
            return False
        state = getattr(self.gateway.settings, 'value', None)
        if not (isinstance(state, dict) and isinstance(self.role, str) and self.role.strip()
                and self.policy is self.gateway.transport and self.policy.standby_release is True
                and self.verified == (getattr(self.policy, 'verified_release', False) is True)
                and self.routes is getattr(self.gateway, 'media_routes', None)
                and self.proof is owner.path_proof and self.ws is owner.ws and not self.ws.closed
                and self.role == state.get('avatar_id') and self.revision == state.get('revision')
                and self.pc is owner.pc and self.source is owner.media
                and self.performance is getattr(owner, 'performance', None)
                and self.video_preparation is getattr(owner, 'video_preparation', None)
                and self.same_tracks(released=released)):
            return False
        if self.legacy:
            return (self.presenter is owner.p and self.release_render is owner.release_render
                    and self.tracks is owner.player)
        return True

    async def stop(self):
        if self.legacy:
            if self.source._released:
                return False
            if self.original_legacy():
                self.source._stopping = True
            return await self.exit_view.stop()
        # A foreign adapter owns its resources. Never invoke its teardown
        # against replacement tracks, even on the original adapter instance.
        return self.same_tracks() and await self.source.stop() is True

    def release(self):
        if self.legacy:
            if self.source._released or self.exit_view.release() is not True:
                return False
            if self.original_legacy():
                self.source._released = True
            return True
        return self.same_tracks() and self.source.release() is True
