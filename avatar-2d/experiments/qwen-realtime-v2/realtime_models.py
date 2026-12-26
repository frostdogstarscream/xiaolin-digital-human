"""Bind one role to an explicit realtime model for the life of a connection."""
from dataclasses import dataclass
from types import MappingProxyType

from adaptive_endpoint import SeedEndpoint
from provider import ProviderAccountError, QwenConnection
from role_profiles import MODEL, SEED_MODEL, voice_for
from seeduplex import SeedConnection


class SessionMismatch(RuntimeError):
    """A routing failure must never trigger a tool or model fallback."""


class QwenAdapter:
    supports_direct_tools = True

    @staticmethod
    def create(options, *, turn_mode, disable_thinking, warm_link, **unused):
        provider = QwenConnection(**options, turn_mode=turn_mode)
        provider.test_disable_thinking = disable_thinking
        if warm_link is not None:
            provider.take_link(warm_link)
        return provider


class SeedAdapter:
    supports_direct_tools = False

    @staticmethod
    def create(options, *, duplex, playback, shield, semantics, **unused):
        provider = SeedConnection(**options)
        provider.duplex = duplex
        if playback is not None:
            provider.playing_reference = playback
        if shield is not None and getattr(provider, 'kiosk_replies', None):
            provider.input_shielded = shield
        provider.endpoint_mode = 'seed_native'
        if duplex and semantics is not None:
            provider.endpoint = SeedEndpoint(provider, semantics)
            provider.endpoint_mode = 'seed_semantic'
        return provider


ADAPTERS = MappingProxyType({
    MODEL: QwenAdapter,
    'qwen-audio-3.1-realtime-plus': QwenAdapter,
    SEED_MODEL: SeedAdapter,
})


@dataclass(frozen=True)
class ModelBinding:
    avatar_id: str
    model: str

    def __post_init__(self):
        if not isinstance(self.model, str) or self.model not in ADAPTERS:
            raise ValueError('Unsupported realtime model')
        voice_for(self.avatar_id, self.model)

    @property
    def voice(self):
        return voice_for(self.avatar_id, self.model)

    @property
    def supports_direct_tools(self):
        return ADAPTERS[self.model].supports_direct_tools

    def create(self, *, instructions, tools, coordinated, vad_threshold, vad_silence_ms,
               turn_mode='server_vad', disable_thinking=False, warm_link=None,
               duplex=False, playback=None, shield=None, semantics=None):
        options = dict(model=self.model, voice=self.voice, instructions=instructions,
                       tools=tools, coordinated=coordinated, vad_threshold=vad_threshold,
                       vad_silence_ms=vad_silence_ms)
        return ADAPTERS[self.model].create(
            options, turn_mode=turn_mode, disable_thinking=disable_thinking, warm_link=warm_link,
            duplex=duplex, playback=playback, shield=shield, semantics=semantics)

    async def connect(self, provider, *, preflight=False):
        try:
            session = await provider.connect()
        except ProviderAccountError:
            raise
        except Exception:
            # Only a failed borrowed handshake can be retried before any user input.
            if preflight or not getattr(provider, 'preconnected', False):
                raise
            session = await provider.connect()
        # Some live session updates omit metadata. Reject contradictions in
        # every mode and require explicit confirmation during a model change.
        if not isinstance(session, dict) or any(
            (preflight or field in session) and session.get(field) != expected
            for field, expected in (('model', self.model), ('voice', self.voice))
        ):
            if not preflight:  # preflight owns a bounded close in its finally block
                await provider.close()
            raise SessionMismatch('Unexpected realtime model or voice')
        return session
