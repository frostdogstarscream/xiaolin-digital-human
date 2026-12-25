"""No browser, live client or other endpoint. Only the in-memory FIFO."""
import unittest
from rtc_gap_shape import HoldQueue,PROFILES,BURST


class Holds(unittest.TestCase):
    def test_clean_and_handshake_unchanged(self):
        seen=[]
        for case in PROFILES:
            q=HoldQueue(case,lambda buf,addr:seen.append((buf,addr)))
            q.submit(100,b'handshake',9)
            q.arm(101)
            q.submit(101.05,b'normal',9)
            self.assertEqual(len(q.q),0)
            self.assertEqual(seen[-2:],[(b'handshake',9),(b'normal',9)])
            with self.assertRaises(ValueError):
                q.arm(102)
        with self.assertRaises(KeyError):
            HoldQueue('unregistered',None)

    def test_rate_bound_order_and_no_loss_on_busy_stream(self):
        for case,starts in PROFILES.items():
            expected,emitted=[],[]
            q=HoldQueue(case,lambda buf,addr:emitted.append((buf,addr)))
            q.arm(50)
            for i in range(16000):
                now=50+i/1000
                packet=(bytes([i%251])*1301,17)
                expected.append(packet)
                q.submit(now,*packet)
                q.flush(now)
            self.assertEqual(expected,emitted)
            stats=q.report()
            self.assertEqual([r['at'] for r in stats['events']],list(starts))
            self.assertEqual(stats['seen'],16000)
            self.assertEqual(stats['pending'],0)
            for t in stats['events']:
                self.assertEqual(t['drained'],t['held'])
                self.assertGreaterEqual(t['flushed'],t['at']+250)
                self.assertLessEqual(t['max_batch'],BURST)
                self.assertLess(t['done'],t['at']+380)
                self.assertGreater(t['batches'],1)

    def test_no_early_timer_delivery_or_bypass(self):
        buf=[]
        q=HoldQueue('once',lambda payload,addr:buf.append(payload))
        q.arm(0)
        q.submit(3.1801,b'first',0)
        q.flush(3.421)
        q.submit(3.428,b'last',0)
        self.assertEqual(buf,[])
        q.flush(3.431)
        self.assertEqual(buf,[b'first',b'last'])
        self.assertEqual(q.report()['delivered'],2)

    def test_invalid_or_unfinished_capture_not_accepted(self):
        for step in ('late','unfinished','empty','overflow','overlap','missing'):
            q=HoldQueue('cluster',lambda *_:None)
            q.arm(0)
            with self.assertRaises(ValueError):
                if step=='late':
                    q.submit(4,b'data',0)
                elif step=='empty':
                    q.submit(3.2,b'',0)
                elif step=='overflow':
                    for _ in range(126):
                        q.submit(3.2,b'x'*16384,0)
                elif step=='overlap':
                    q.submit(3.2,b'first',0)
                    q.submit(7,b'second',0)
                else:
                    if step=='unfinished':
                        q.submit(3.2,b'body',0)
                    q.report()
            self.assertTrue(q.failed)
            self.assertEqual(q.pending,0)
            self.assertFalse(q.q)
            with self.assertRaises(ValueError):
                q.report()
