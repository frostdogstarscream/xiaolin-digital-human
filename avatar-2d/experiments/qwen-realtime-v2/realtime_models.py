"""Bind one role to an explicit realtime model for the life of a connection."""
import asyncio
import base64
import json
import time
import weakref
from dataclasses import dataclass
from types import MappingProxyType

from adaptive_endpoint import SeedEndpoint
from provider import QwenConnection
from role_profiles import MODEL, SEED_MODEL, voice_for
from seeduplex import SeedConnection


class SessionMismatch(RuntimeError):
    """A routing failure must never trigger a tool or model fallback."""


@dataclass(frozen=True, slots=True)
class ModelEvent:
    kind: str
    response_id: str | None
    received_at: float
    payload: dict


_UNSET = object()


class RealtimeChannel:
    """One runtime per connection, including while an old socket is retiring."""
    def __init__(self, provider):
        try:
            self._provider = weakref.ref(provider)
        except TypeError:
            # Slot-only test doubles may lack weak references.
            self._provider = lambda: provider
        self._closing = None

    @property
    def provider(self):
        provider = self._provider()
        if provider is None:
            raise SessionMismatch("Provider was retired")
        return provider

    @property
    def native_input(self):
        return False

    @property
    def duplex(self):
        return False

    @property
    def owned_cancel(self):
        return False

    @property
    def trace_qwen(self):
        return type(self.provider) is QwenConnection and hasattr(self.provider, "opened_at")

    async def receive(self):
        data = await self.provider.receive()
        arrived = time.monotonic()
        if not isinstance(data, dict) or not isinstance(data.get("type"), str):
            raise ValueError("Invalid realtime event")
        # No conversion of native metadata, audio or clock fields.
        return ModelEvent(data["type"], data.get("response_id"), arrived, data)

    async def _send(self, kind, **fields):
        if self._closing is not None:
            raise SessionMismatch("Channel is closing")
        await self.provider.send(kind, **fields)

    async def append(self, pcm, *, history=False):
        options = {"history": True} if history else {}
        await self._send("input_audio_buffer.append", audio=base64.b64encode(pcm).decode(), **options)

    async def update(self, settings):
        await self._send("session.update", session=settings)

    async def submit_text(self, value):
        content = [dict(type="input_text", text=value)]
        await self._send("conversation.item.create", item=dict(type="message", role="user", content=content))

    async def clear_input(self):
        await self._send("input_audio_buffer.clear")

    async def cancel(self, *, owner=_UNSET):
        await self._send("response.cancel")

    async def truncate(self, item_id, position_ms):
        await self._send("conversation.item.truncate", item_id=item_id, content_index=0,
                         audio_end_ms=position_ms)

    async def tool_result(self, call_id, result, *, cancelled=False):
        output = json.dumps(result, ensure_ascii=cancelled)
        await self._send("conversation.item.create",
                         item=dict(type="function_call_output", call_id=call_id, output=output))

    async def answer_once(self, call, result=None, *, cancelled=False):
        # Claim before the first await. An interrupt can arrive while the
        # WebSocket write is suspended. Never report success and cancellation.
        if call.get("answered"):
            return False
        call["answered"] = True
        if cancelled:
            await self.abandon_tool(call["call_id"])
        else:
            await self.tool_result(call["call_id"], result)
        return True

    async def abandon_tool(self, call_id):
        if self.duplex:
            return
        await self.tool_result(call_id, dict(
            coordinated=False, status="cancelled",
            message="旧轮次已取消，不要重试。外部操作若已开始可能已执行，不能据此声称成功。"), cancelled=True)

    async def respond(self, *, after_tools=False, instructions=None):
        if not after_tools and instructions is None:
            await self._send("response.create")
            return
        payload = dict(modalities=["audio", "text"], tool_choice="none")
        if instructions is not None:
            payload["instructions"] = instructions
        await self._send("response.create", response=payload)

    async def close(self):
        if self._closing is None:
            self._closing = asyncio.ensure_future(self.provider.close())
        await self._closing


class SeedChannel(RealtimeChannel):
    @property
    def native_input(self):
        return True

    @property
    def duplex(self):
        return bool(self.provider.duplex)

    @property
    def owned_cancel(self):
        return bool(self.duplex or self.provider.kiosk_replies)

    async def cancel(self, *, owner=_UNSET):
        if self.owned_cancel and owner is not _UNSET:
            await self._send("response.cancel", owner=owner)
        else:
            await super().cancel()

    async def submit_text(self, value):
        raise ValueError("The native duplex adapter only accepts audio")


def channel_for(provider):
    """No global cache. A connection can never inherit a different owner's channel."""
    if provider is None:
        raise SessionMismatch("No active realtime connection")
    attrs = getattr(provider, "__dict__", {})
    current = attrs.get("_avatar_runtime")
    if isinstance(current, RealtimeChannel) and current.provider is provider:
        return current
    adapter = SeedChannel if isinstance(provider, SeedConnection) else RealtimeChannel
    channel = adapter(provider)
    attrs["_avatar_runtime"] = channel
    return channel


def warm_qwen(model):
    if ADAPTERS.get(model) is not QwenAdapter:
        raise ValueError("This model does not use a Qwen warm link")
    return QwenConnection(model=model)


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
                await channel_for(provider).close()
            raise SessionMismatch('Unexpected realtime model or voice')
        return session
