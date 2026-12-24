import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

from render_backend import Delivery, RenderCapabilities, RenderRegistry, live_capabilities
from rtc_transport import server_tracks


def client():
    return RenderCapabilities("puppet", Delivery.LOCAL, 30, 16000, True, "client", False)


class RendererRoutes(unittest.IsolatedAsyncioTestCase):
    def test_real_advertisements_and_independent_clocks(self):
        for backend, rate in (("dit-v2", 50), ("wav2lip", 50), ("musetalk", 25)):
            spec = live_capabilities(backend)
            spec.require(Delivery.SERVER, fps=rate, actions=True, interrupt=True)
            self.assertEqual(spec.sample_at(rate * 14400), 230400000)
            self.assertTrue(spec.prewarm)
            self.assertEqual(spec.switchable, backend == "dit-v2")
        with self.assertRaises(ValueError):
            live_capabilities("musetalk").require(Delivery.SERVER, fps=50)
        self.assertEqual([client().sample_at(n) for n in range(4)], [0, 533, 1066, 1600])
        for patch in (dict(resource_owner="session"), dict(fps=0), dict(can_cancel="false"),
                      dict(sample_rate=-1), dict(delivery="client_render")):
            with self.assertRaises(ValueError):
                replace(client(), **patch)
        with self.assertRaises(ValueError):
            client().sample_at(-1)

    async def test_only_engine_transport_exposes_tracks(self):
        registry = RenderRegistry()
        for spec in (client(), live_capabilities("dit-v2"),
                     replace(client(), backend="cloud", delivery=Delivery.EXTERNAL,
                             resource_owner="backend")):
            tracks = SimpleNamespace(audio=object(), video=object()) if spec.delivery == Delivery.SERVER else None
            media = SimpleNamespace(capabilities=spec, tracks=tracks)
            factory = AsyncMock(return_value=media)
            registry.register(spec, factory)
            actual = await registry.open(spec.backend, "studio-amber", spec.delivery)
            factory.assert_awaited_once_with("studio-amber")
            if tracks:
                self.assertIs(server_tracks(actual), tracks)
            else:
                with self.assertRaises(ValueError):
                    server_tracks(actual)
            with self.assertRaises(ValueError):
                registry.register(spec, factory)
        with self.assertRaises(ValueError):
            registry.describe("unknown")

    async def test_decline_unsupported_requirements_before_allocate(self):
        registry = RenderRegistry()
        spec = replace(client(), can_cancel=False)
        factory = AsyncMock()
        registry.register(spec, factory)
        for options in [dict(interrupt=True), dict(fps=50), dict(actions=True)]:
            with self.assertRaises(ValueError):
                await registry.open(spec.backend, "studio-amber", Delivery.LOCAL, **options)
        with self.assertRaises(ValueError):
            await registry.open(spec.backend, "studio-amber", Delivery.SERVER)
        factory.assert_not_called()

    async def test_faulty_registration_released_before_consumer(self):
        for spec, actual, tracks in [
            (client(), client(), object()),
            (client(), live_capabilities("wav2lip"), None),
            (live_capabilities("dit-v2"), live_capabilities("dit-v2"), SimpleNamespace(audio=1)),
        ]:
            registry = RenderRegistry()
            media = SimpleNamespace(capabilities=actual, tracks=tracks,
                                    stop=AsyncMock(return_value=True), release=Mock())
            registry.register(spec, AsyncMock(return_value=media))
            with self.assertRaises(ValueError):
                await registry.open(spec.backend, "studio-amber", spec.delivery)
            media.stop.assert_awaited_once()
            media.release.assert_called_once()
