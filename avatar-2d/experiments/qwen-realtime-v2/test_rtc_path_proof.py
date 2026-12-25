"""Offline validation guard and lifetime for the data-only standby check."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from rtc_path_proof import StandbyProof, bind, checked_answer, enabled, offer


def request():
    return dict(type='route_check',tier=0,ticket='a'*32,ufrag='abcd',password='1'*24,
                fingerprint=':'.join(['AB']*32))


class DescriptionTests(unittest.TestCase):
    def test_build_our_own_data_only_offer(self):
        sdp=offer(request())
        self.assertEqual(sdp.count('m='),1)
        self.assertIn('m=application ',sdp)
        for forbidden in ['m=audio','m=video','a=candidate','a=end-of-candidates']:
            self.assertNotIn(forbidden,sdp)
        for bad in [dict(sdp=sdp),dict(type='offer'),dict(ticket='B'*32),dict(tier=True),dict(tier=2),
                    dict(ufrag='abc'),dict(ufrag='1234\r\na=candidate:0'),dict(password='a'*129),
                    dict(fingerprint='00:FF'),dict(ticket=[]),dict(password=None)]:
            with self.subTest(field=next(iter(bad))),self.assertRaises(ValueError):
                offer(dict(request(),**bad))

    def test_only_sender_host_and_one_udp_endpoint(self):
        host='192.0.2.1'
        line='a=candidate:1 1 udp 121 192.0.2.1 30001 typ host\r\n'
        sdp=offer(request())+line
        self.assertEqual(checked_answer(sdp,host),sdp)
        for wrong in [sdp+line,sdp+'m=audio 9 RTP/SAVPF 111\r\n',sdp.replace(host,'192.0.2.2'),
                      sdp.replace('host','relay'),sdp.replace('udp','tcp'),sdp.replace('30001','1')]:
            with self.assertRaises(ValueError):
                checked_answer(wrong,host)

    def test_validation_gate_and_current_waiting_owner(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            config=dict(trial='b3',slice_tcp=True,relay_recovery=True,standby_release=False,
                        stats_timeout=False,bundle_host='192.0.2.2')
            policy=SimpleNamespace(**config)
            self.assertFalse(enabled(policy,'1',root=root))
            (root/'.validating').touch()
            self.assertFalse(enabled(policy,'',root=root))
            self.assertTrue(enabled(policy,'1',root=root))
            with self.assertRaises(ValueError):
                enabled(policy,'true',root=root)
            for bad in [dict(slice_tcp=False),dict(relay_recovery=False),dict(stats_timeout=True),
                        dict(standby_release=True),dict(bundle_host=None)]:
                with self.assertRaises(ValueError):
                    enabled(SimpleNamespace(**{**config,**bad}),'1',root=root)
            gateway=SimpleNamespace(transport=policy)
            owner=SimpleNamespace(gateway=gateway,acceptance=True,background_task=asyncio.create_task,
                                  emit=AsyncMock(),closed=False,ws=SimpleNamespace(closed=False),
                                  awake=False,wake_listening=True,provider=None,fay_active=False,
                                  user_speaking=False,playback_active=False,idle=asyncio.Event(),
                                  pc=SimpleNamespace(connectionState='connected'),player=object(),
                                  lifetime=SimpleNamespace(negotiating=None))
            gateway.owner=owner
            owner.idle.set()
            origin='https://127.0.0.1:6445'
            self.assertIsNone(bind(owner,origin[:-1]+'4',root=root))
            owner.acceptance=False
            self.assertIsNone(bind(owner,origin,root=root))
            owner.acceptance=True
            p=bind(owner,origin,root=root)
            self.assertTrue(p.ready())
            for target,key,value in [(owner,'closed',True),(owner.ws,'closed',True),(owner,'awake',True),
                     (owner,'provider',object()),(owner,'fay_active',True),(owner,'playback_active',True),
                     (owner,'user_speaking',True),(owner,'wake_listening',False),(owner,'player',None),
                     (owner.lifetime,'negotiating',object()),(owner.pc,'connectionState','disconnected'),
                     (gateway,'owner',object())]:
                with patch.object(target,key,value):
                    self.assertFalse(p.ready())
                    self.assertFalse(p.accept(request()))
            owner.idle.clear()
            self.assertFalse(p.ready())
            owner.idle.set()
            (root/'activated.json').touch()
            self.assertFalse(enabled(policy,'1',root=root))
            self.assertFalse(p.ready())


class LifetimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_overlap_and_bounded_requests(self):
        now=[0]
        obj=StandbyProof('127.0.0.1',lambda:True,asyncio.create_task,AsyncMock(),clock=lambda:now[0])
        req=request()
        self.assertFalse(obj.accept(dict(req,password='')))
        close=dict(type='route_done',ticket=req['ticket'])
        self.assertTrue(obj.accept(req))
        self.assertFalse(obj.accept(dict(req,ticket='b'*32)))
        self.assertFalse(obj.accept(dict(close,ticket='b'*32)))
        self.assertFalse(obj.current[1].is_set())
        self.assertTrue(obj.accept(close))
        # Queue only while the previous peer is retiring.
        self.assertTrue(obj.accept(dict(req,ticket='b'*32)))
        self.assertFalse(obj.accept(close))
        self.assertTrue(obj.accept(dict(close,ticket='b'*32)))
        await obj.task
        self.assertFalse(obj.accept(req))
        now[0]=25
        self.assertTrue(obj.accept(req))
        self.assertTrue(obj.accept(close))
        await obj.task
        self.assertEqual(obj.counts['opened'],0)
        self.assertIsNone(obj.current)
        obj.emit.assert_not_called()

    async def test_cleanup_runs_on_failure_and_session_cancellation(self):
        for cancel in (False,True):
            entered=asyncio.Event()
            async def exercise(*args):
                entered.set()
                if cancel:
                    await asyncio.Future()
                raise RuntimeError('fixture')
            peer=SimpleNamespace(close=AsyncMock())
            with patch('aiortc.RTCPeerConnection',return_value=peer):
                obj=StandbyProof('127.0.0.1',lambda:True,asyncio.create_task,AsyncMock())
                obj._exchange=exercise
                self.assertTrue(obj.accept(request()))
                await asyncio.wait_for(entered.wait(),2)
                if cancel:
                    obj.task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await obj.task
                else:
                    await obj.task
                peer.close.assert_awaited_once()
                self.assertIsNone(obj.current)
                self.assertEqual(obj.counts['closed'],1)
                self.assertEqual(obj.counts['failed'],int(not cancel))
