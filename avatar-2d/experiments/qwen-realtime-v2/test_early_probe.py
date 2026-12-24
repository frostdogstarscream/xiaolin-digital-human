import asyncio
import unittest

from adaptive_endpoint import ContinuationGuard


SPEECH = b'\0\x08' * 6400
SILENCE = bytes(640)


class EarlyProbe(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def feed(guard, pcm, width=20):
        step=width*32
        return b''.join(guard.feed(pcm[i:i+step],True) for i in range(0,len(pcm),step))

    def test_only_supported_kiosk_guard_changes_deadline(self):
        for options in (dict(), dict(margin=True,short=True), dict(margin=True,score=lambda _:None),
                        dict(margin=1)):
            g=ContinuationGuard(early=True,**options)
            self.assertFalse(g.early)
            self.assertEqual(g.probe_timeout,.36)
        g=ContinuationGuard(margin=True,early=True)
        self.assertTrue(g.early)
        self.assertEqual(g.probe_timeout,.43)
        self.assertEqual(g.hold_ms,1360)

    async def test_private_probe_moves_earlier_without_changing_audio_or_normal_stop(self):
        for early in (False,True):
            for width in (20,40,80,100):
                seen=[]
                async def lookup(pcm):
                    seen.append(pcm)
                    return 'normal'
                g=ContinuationGuard(lookup,margin=True,early=early)
                self.assertEqual(self.feed(g,SPEECH,width),SPEECH)
                sent=bytearray()
                for i in range(1,27):
                    sent.extend(g.feed(SILENCE,True))
                    if i<26:
                        self.assertEqual(len(sent),min(i,7)*640)
                    await asyncio.sleep(0)
                self.assertEqual(seen,[SPEECH+SILENCE*(4 if early else 8)])
                self.assertEqual(sent,bytes(520*32))
                info=g.stopped()
                self.assertEqual(info['endpoint_probes'],1)
                self.assertEqual(info['endpoint_release_ms'],520)
                self.assertEqual(info['endpoint_probe_start_ms'],80 if early else 160)
                self.assertFalse(info['endpoint_expired'])

    async def test_a_probe_can_finish_after_360_ms_and_before_the_same_release(self):
        # Release the result after the 80+380 ms position in the PCM stream.
        event=asyncio.Event()
        async def lookup(_):
            await event.wait()
            return 'hold'
        g=ContinuationGuard(lookup,margin=True,early=True)
        self.feed(g,SPEECH)
        prefix=self.feed(g,SILENCE*23)
        self.assertEqual(prefix,SILENCE*7)
        event.set()
        await g.task
        self.assertEqual(self.feed(g,SILENCE*41),b'')
        self.assertEqual(self.feed(g,SPEECH),SILENCE*4+SPEECH)
        row=g.stopped()
        self.assertEqual((row['endpoint_holds'],row['endpoint_resumes'],row['endpoint_late_resumes']),(1,1,0))
        self.assertEqual(g.stopped()['endpoint_holds'],0)

    async def test_expired_and_cancelled_are_distinct_and_do_not_leak(self):
        event=asyncio.Event()
        async def blocked(_):
            await event.wait()
            return 'hold'
        g=ContinuationGuard(blocked,margin=True,early=True)
        self.feed(g,SPEECH)
        self.assertEqual(self.feed(g,SILENCE*5),SILENCE*5)
        first=g.task
        self.assertEqual(self.feed(g,SPEECH),SPEECH)
        await asyncio.sleep(0)
        self.assertTrue(first.cancelled())
        self.assertEqual(self.feed(g,SILENCE*26),SILENCE*26)
        self.assertEqual(self.feed(g,SPEECH),SPEECH)
        row=g.stopped()
        self.assertEqual([row[k] for k in ('endpoint_probes','endpoint_cancelled',
                        'endpoint_expired','endpoint_late_resumes')],[2,1,1,1])
        event.set()
        await asyncio.sleep(0)
        self.assertEqual(g.stopped()['endpoint_probes'],0)
        self.assertIsNone(g.task)

    async def test_timeout_preserves_fallback_and_probe_duration(self):
        async def timeout(_):
            raise asyncio.TimeoutError
        g=ContinuationGuard(timeout,margin=True,early=True)
        self.feed(g,SPEECH+SILENCE*4)
        await g.task
        self.assertEqual(self.feed(g,SILENCE*22),SILENCE*22)
        row=g.stopped()
        self.assertTrue(row['endpoint_timeout'])
        self.assertEqual((row['endpoint_path'],row['endpoint_release_ms'],row['endpoint_expired']),
                         ('fallback',520,1))
        self.assertIsInstance(row['endpoint_probe_peak_ms'],int)
