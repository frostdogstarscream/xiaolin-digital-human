"""Check the packaged ICE collector without STUN/TURN or a public socket."""
import asyncio
import os
import sys
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch

from aioice import ice
from aiortc import rtcicetransport

import cloud_runtime


class IceTests(unittest.IsolatedAsyncioTestCase):
    def test_peizong_relay_budget_and_loopback_scope(self):
        relay = Obj(type="relay", component=1, transport="udp")
        with patch.dict(os.environ, {"PEIZONG_PREVIEW":"1"}):
            self.assertEqual(cloud_runtime.ice_budget([relay], 5), .35)
            self.assertEqual(cloud_runtime.ice_budget([relay], .1), .1)
            self.assertEqual(cloud_runtime.ice_budget([], 5), 5)
        private, public = '192.168.0.10', '192.0.2.10'
        for port in (9999, 10000, 10049, 10050, 10300):
            addr = (public, port)
            wire = cloud_runtime._relay_address(addr, public, private)
            self.assertEqual(wire, (private, port) if 10000 <= port <= 10049 else addr)
            self.assertEqual(cloud_runtime._relay_address(wire, private, public), addr)
        addr = ('192.0.2.11', 10000)
        self.assertEqual(cloud_runtime._relay_address(addr, public, private), addr)

    async def test_advertised_address_does_not_change_bound_socket(self):
        public, private = '192.0.2.10', '192.168.0.10'
        loop = asyncio.get_running_loop()
        sock = Obj(setsockopt=lambda *args: None)
        transport = Obj(get_extra_info=lambda k: sock if k == 'socket' else (private, 10300))
        async def bind(factory, local_addr):
            self.assertEqual(local_addr[0], private)
            return transport, factory()
        for preview, enabled, expected in [('1','0',private),('0','1',private),('1','1',public)]:
            env = dict(PEIZONG_PREVIEW=preview, PEIZONG_LOCAL_TURN=enabled,
                       XIAOLIN_TURN_HOST=public, XIAOLIN_BIND_IP=private)
            server = Obj(rtc_manager=Obj(RTCPeerConnection=object))
            with patch.dict(sys.modules, {"server":server}), patch.dict(os.environ,env), \
                 patch.object(rtcicetransport, "Connection", ice.Connection), \
                 patch.object(loop, "create_datagram_endpoint", bind):
                cloud_runtime.configure_rtc()
                conn = rtcicetransport.Connection(ice_controlling=False)
                candidates = await conn.get_component_candidates(1, [private])
                self.assertEqual((candidates[0].host, candidates[0].port), (expected,10300))
                self.assertEqual(conn._protocols[0].local_candidate.host, private)
                if expected == public:
                    # RTCP-mux uses component 1 only. Component 2 can
                    # otherwise shadow the same incoming transport address.
                    for component in (2, 1):
                        await conn.add_remote_candidate(ice.Candidate(
                            foundation="1", component=component, transport="udp",
                            priority=100, host="192.0.2.11", port=10005, type="relay"))
                    await conn.add_remote_candidate(None)
                    self.assertEqual([c.component for c in conn.remote_candidates], [1])
                conn._protocols.clear()
                await conn.close()

    def test_requires_direct_and_fallback_udp_candidates(self):
        udp = lambda kind: Obj(type=kind, component=1, transport="UDP")
        for types in [[], ["host"], ["relay"], ["srflx"]]:
            self.assertEqual(cloud_runtime.ice_budget(list(map(udp, types)), 5), 5)
        pair = list(map(udp, ["srflx", "relay"]))
        self.assertEqual(cloud_runtime.ice_budget(pair, 5), .2)
        self.assertEqual(cloud_runtime.ice_budget(pair, .1), .1)
        pair[1].transport = "tcp"
        self.assertEqual(cloud_runtime.ice_budget(pair, 5), 5)

    async def test_stun_keeps_early_results_and_never_restarts_the_turn_deadline(self):
        server = Obj(rtc_manager=Obj(RTCPeerConnection=object))
        loop = asyncio.get_running_loop()
        sock = Obj(setsockopt=lambda *args: None)
        transport = Obj(get_extra_info=lambda key: sock if key=="socket" else ("127.0.0.1",49210))
        async def bind(*args, **kwargs):
            return transport, Obj()
        async def turn(self, component, addresses, timeout):
            self.assert_empty = not addresses
            await asyncio.sleep(timeout)
            return ["relay"]
        for slow in (False, True):
            closed = asyncio.Event()
            async def stun(*args):
                try:
                    if slow:
                        await asyncio.sleep(5)
                    return "reflexive", None
                finally:
                    closed.set()
            with patch.dict(sys.modules, {"server":server}), \
                 patch.dict(os.environ, {"XIAOLIN_TURN_HOST":"example.test","XIAOLIN_BIND_IP":""}), \
                 patch.object(rtcicetransport, "Connection",ice.Connection), \
                 patch.object(loop, "create_datagram_endpoint",bind), \
                 patch.object(ice.Connection, "get_component_candidates",turn), \
                 patch.object(ice, "server_reflexive_candidate",stun), \
                 patch.object(asyncio,"wait",wraps=asyncio.wait) as waits:
                server.rtc_manager.RTCPeerConnection=object
                cloud_runtime.configure_rtc()
                conn=rtcicetransport.Connection(ice_controlling=False,stun_server=("example.test",3478))
                result=await conn.get_component_candidates(1,["127.0.0.1"],timeout=.02)
                self.assertTrue(conn.assert_empty)
                self.assertLess(waits.call_args.kwargs["timeout"],.005)
                self.assertTrue(closed.is_set())
                self.assertEqual(result[1:],["relay"] if slow else ["relay","reflexive"])
                conn._protocols.clear()
                await conn.close()
