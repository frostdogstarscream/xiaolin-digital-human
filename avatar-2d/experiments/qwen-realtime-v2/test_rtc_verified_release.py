"""Bound the optional pairing of two-way checks and confirmed retirement."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from rtc_path_proof import RouteReceipts, StandbyProof, enabled
from rtc_transport import TransportPolicy
from test_rtc_path_proof import request


class ConfirmationTests(unittest.TestCase):
    def test_one_explicit_combination_only(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            def resolve(host='192.0.2.2',studio=True,**extra):
                flags=dict(TRIAL='b3',SLICE='1',RELAY_RECOVERY='1',PATH_PROOF='1',
                           STANDBY_RELEASE='verified')
                flags.update(extra)
                return TransportPolicy.resolve(bundle_host=host,studio=studio,root=root,
                    env={'AVATAR_RTC_'+k:v for k,v in flags.items()})
            self.assertFalse(resolve().verified_release)
            (root/'.validating').touch()
            p=resolve()
            self.assertTrue(p.summary()['verified_release'] and p.summary()['standby_release'])
            self.assertTrue(enabled(p,'1',root=root))
            self.assertFalse(resolve(studio=False).standby_release)
            self.assertFalse(resolve(TRIAL='').verified_release)
            self.assertFalse(resolve(STANDBY_RELEASE='').verified_release)
            with self.assertRaises(ValueError):
                enabled(resolve(STANDBY_RELEASE='1'),'1',root=root)
            for flag in [dict(host=None),dict(PATH_PROOF=''),dict(PATH_PROOF='true'),dict(SLICE=''),
                         dict(PEER_DEADLINE='1'),dict(RELAY_RECOVERY=''),dict(STATS_TIMEOUT='1'),
                         dict(REPAIR_BUDGET='limit'),dict(MAIN='6800'),dict(PLAYOUT_METER='1')]:
                with self.subTest(flag=flag),self.assertRaises(ValueError):
                    resolve(**flag)
            (root/'activated.json').touch()
            self.assertFalse(enabled(p,'1',root=root))
            self.assertFalse(resolve().verified_release)

    def test_two_recent_distinct_confirmations_on_the_same_route(self):
        for mode in ('ok','missing','no_reply','mixed','duplicate','reused','wrong','extra',
                     'integer','aged','early','stale','superseded','reversed'):
            with self.subTest(mode=mode):
                r=RouteReceipts()
                for i in range(2):
                    ticket=('a' if not i or mode=='reused' else 'b')*32
                    start=(19 if mode=='early' else 70 if mode=='stale' else 30)*i
                    r.begin(dict(ticket=ticket,tier=i if mode=='mixed' else 1),start)
                    if not (i and mode in ('no_reply','reversed')):
                        r.reply(ticket)
                    done=dict(ticket=ticket,type='route_done',verified=True)
                    if i and mode=='missing':
                        del done['verified']
                    if i and mode=='wrong':
                        done['ticket']='c'*32
                    if i and mode=='extra':
                        done['extra']=True
                    if i and mode=='integer':
                        done['verified']=1
                    r.finish(done,start+(4 if i and mode=='aged' else 1))
                    if i and mode=='reversed':
                        r.reply(ticket)
                    if i and mode=='duplicate':
                        r.finish(done,start+1)
                self.assertEqual(r.eligible(start+1),mode in ('ok','superseded'))
                self.assertFalse(r.eligible(start+5))
                if mode=='superseded':
                    r.begin(dict(ticket='d'*32,tier=1),start+1)
                    self.assertFalse(r.eligible(start+2))
                    self.assertEqual(len(r.rounds),2)


class RetirementTests(unittest.IsolatedAsyncioTestCase):
    async def test_data_peer_must_finish_before_verified_retirement(self):
        for stall in (False,True):
            with self.subTest(stall=stall):
                now=[0]
                receipts=StandbyProof('127.0.0.1',lambda:True,asyncio.create_task,AsyncMock(),
                                      clock=lambda:now[0],verified_release=True)
                self.assertFalse(await receipts.retired())
                closed=asyncio.Event()
                peers=[]

                async def exchange(pc,sdp,ticket,done):
                    receipts.receipts.reply(ticket)
                    pc.sent.set()
                    await done.wait()

                receipts._exchange=exchange
                for i in range(2):
                    now[0]=30*i
                    pc=SimpleNamespace(sent=asyncio.Event(),close=AsyncMock())
                    peers.append(pc)
                    if i:
                        pc.close.side_effect=closed.wait
                    ticket=('b' if i else 'a')*32
                    with patch('aiortc.RTCPeerConnection',return_value=pc):
                        self.assertTrue(receipts.accept(dict(request(),ticket=ticket)))
                        await asyncio.wait_for(pc.sent.wait(),1)
                        self.assertTrue(receipts.accept(dict(type='route_done',ticket=ticket,verified=True)))
                        if not i:
                            await receipts.task
                            self.assertFalse(await receipts.retired())
                        else:
                            if not stall:
                                asyncio.get_running_loop().call_soon(closed.set)
                            self.assertEqual(await receipts.retired(),not stall)
                            self.assertFalse(receipts.task.cancelled())
                            closed.set()
                            await receipts.task
                self.assertEqual(receipts.counts['closed'],2)
                self.assertTrue(await receipts.retired())
                receipts.validating=lambda:False
                self.assertFalse(await receipts.retired())
                receipts.validating=lambda:True
                for peer in peers:
                    peer.close.assert_awaited_once()
                now[0]+=5
                self.assertFalse(await receipts.retired())

    async def test_replaced_or_cancelled_cleanup_cannot_acknowledge(self):
        for cause in ('exception','cancel','replace','unbalanced'):
            p=StandbyProof('127.0.0.1',lambda:True,asyncio.create_task,AsyncMock(),
                           clock=lambda:31,verified_release=True)
            for i in range(2):
                ticket=str(i)*32
                p.receipts.begin(dict(ticket=ticket,tier=0),30*i)
                p.receipts.reply(ticket)
                p.receipts.finish(dict(type='route_done',ticket=ticket,verified=True),30*i+1)
            p.task=asyncio.get_running_loop().create_future()
            if cause=='cancel':
                p.task.cancel()
            elif cause=='exception':
                p.task.set_exception(RuntimeError('close failed'))
            elif cause=='replace':
                def replace():
                    p.task.set_result(None)
                    p.task=None
                asyncio.get_running_loop().call_soon(replace)
            else:
                p.task.set_result(None)
                p.counts['opened']=1
            self.assertFalse(await p.retired())


if __name__=='__main__':
    unittest.main()
