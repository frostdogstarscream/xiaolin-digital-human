"""One disposable Flash readiness check. Never send audio or start a reply.

The probe has no effect on gateway startup. Invoke explicitly, once, before
opening a new online measurement group, not once per user turn.
"""
import argparse
import asyncio
import json
import time

from provider import ProviderAccountError, ProviderError, QwenConnection
from realtime_models import ModelBinding, SessionMismatch
from role_profiles import MODEL

FLASH = 'qwen-audio-3.1-realtime-flash'
DEADLINE = 15.0
GRACE = .25
CLOSE = 2.0


def category(exc):
    """Only fixed values may leave the probe, even for unknown provider data."""
    if isinstance(exc, ProviderAccountError):
        return 'account'
    if isinstance(exc, SessionMismatch):
        return 'identity'
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return 'timeout'
    if isinstance(exc, ProviderError):
        return 'provider'
    if isinstance(exc, OSError):
        return 'network'
    return 'unavailable'


class ReadinessPeer(QwenConnection):
    """One owned connection. No retries, audio channel or tool invocation."""

    def __init__(self, binding):
        super().__init__(model=binding.model, voice=binding.voice,
                         instructions='Only answer in Chinese.', tools=[])
        self.dialed = self.updated = self.cleanup_failed = False

    async def open_link(self):
        if self.dialed:
            raise ProviderError('Duplicate connection')
        self.dialed = True
        await super().open_link()

    async def send(self, kind, **data):
        if self.updated or kind != 'session.update' or data['session']['tools']:
            raise ProviderError('Unexpected readiness payload')
        self.updated = True
        await super().send(kind, **data)

    async def _close_rejected(self):
        await self.close()

    async def close(self):
        # The provider can call close during cancellation, before verify's
        # outer cleanup runs. Bound that path too, preserving the first error.
        ws, self.ws = self.ws, None
        if ws is None:
            return
        try:
            await asyncio.wait_for(ws.close(), timeout=CLOSE)
            if not ws.closed:
                raise ProviderError('Close not confirmed')
        except (Exception, asyncio.CancelledError) as exc:
            self.cleanup_failed = True
            transport = getattr(ws, 'transport', None)
            if transport is not None:
                try:
                    transport.abort()
                except Exception:
                    pass
            if isinstance(exc, asyncio.CancelledError):
                raise


async def settle(peer, binding):
    # A created/updated message can have a refusal queued right behind it.
    # A timeout from receive itself must not be mistaken for healthy silence.
    stop = time.monotonic() + GRACE
    for _ in range(16):
        remaining = stop - time.monotonic()
        if remaining <= 0:
            break
        read = asyncio.create_task(peer.receive())
        try:
            done, _ = await asyncio.wait({read}, timeout=remaining)
            if not done:
                break
            event = read.result()
            if event.get('type') != 'session.updated':
                raise ProviderError('Unexpected event before audio')
            info = event.get('session')
            if (not isinstance(info, dict) or info.get('model') != binding.model or
                    info.get('voice') != binding.voice):
                raise SessionMismatch('Changed identity')
        finally:
            if not read.done():
                read.cancel()
            await asyncio.gather(read, return_exceptions=True)
    else:
        raise ProviderError('Unstable session')
    if peer.ws is None or peer.ws.closed:
        raise ProviderError('Socket closed before readiness')


async def verify(avatar_id):
    """No raw response, prompt, URL, role, voice or request identifier in output."""
    result = dict(ready=False, phase='configuration', reason='unavailable',
                  created_ms=None, updated_ms=None, elapsed_ms=None, released=False)
    start = time.perf_counter()
    peer = None

    def elapsed():
        return round((time.perf_counter() - start) * 1000, 2)

    async def handshake():
        result['phase'] = 'open'
        await peer.open_link()
        result['created_ms'] = elapsed()
        result['phase'] = 'update'
        # No fallback, borrowed retry, or acceptance of absent identity.
        await binding.connect(peer, preflight=True)
        result['updated_ms'] = elapsed()
        result['phase'] = 'settle'
        await settle(peer, binding)

    try:
        if MODEL != FLASH:
            raise ValueError('Unexpected default model')
        binding = ModelBinding(avatar_id, FLASH)
        peer = ReadinessPeer(binding)
        await asyncio.wait_for(handshake(), timeout=DEADLINE)
        result.update(phase='verified', reason='ok')
    except Exception as exc:
        result['reason'] = category(exc)
    finally:
        if peer is not None:
            await peer.close()
            result['released'] = peer.ws is None and not peer.cleanup_failed
            if not result['released'] and result['reason'] == 'ok':
                result.update(phase='close', reason='cleanup')
        result['elapsed_ms'] = elapsed()
    result['ready'] = result['reason'] == 'ok' and result['released']
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live-avatar', required=True, help='Use the existing Flash config for this role')
    args = parser.parse_args()
    summary = asyncio.run(verify(args.live_avatar))
    print(json.dumps(summary, allow_nan=False))
    return 0 if summary['ready'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
