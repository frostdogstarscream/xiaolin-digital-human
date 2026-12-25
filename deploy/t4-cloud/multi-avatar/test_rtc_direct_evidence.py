import unittest
from rtc_gap_audit import direct_schedule,check_queue,expect,windows
from test_rtc_gap_audit import sample,snap


class DirectEvidence(unittest.TestCase):
    def test_both_orders_and_offsets(self):
        jobs=direct_schedule()
        self.assertEqual([t['slot']for t in jobs],[f'H{i+1:02}'for i in range(64)])
        conditions=[(t['mode'],t['offset_ms']) for t in jobs]
        self.assertEqual(conditions,conditions[::-1])
        self.assertEqual(len(set(conditions)),8)
        self.assertEqual(''.join(t['arm']for t in jobs),'ABBA'*16)
        self.assertTrue(all((r['cutoff'],r['offset_ms'])in (('4','0'),('5','650'))for r in jobs))

    def test_route_cannot_be_relabelled(self):
        with self.assertRaises(ValueError):
            expect(sample(),60,0,0,'B',1)
        with self.assertRaises(ValueError):
            expect(sample(route_id=1),60,0,0,'B',2)
        frames=[snap(0),snap(1)]
        job=dict(slot='test',mode='once',arm='B',offset_ms='650')
        with self.assertRaises(ValueError):
            windows(dict(samples=frames),job)
        frames[-1]['gap']['row']['route_id']=1
        self.assertEqual(windows(dict(samples=frames),job)[0]['applied'],1)

    def test_stream_and_queue_must_agree_and_detach(self):
        item=dict(at=3830,first=3834,flushed=4084,done=4122,held=100,drained=100,
                  peak=90000,batches=7,max_batch=23000)
        packet=dict(holds=dict(pending=0,seen=888,delivered=888,events=[item]),
                    egress=dict(submitted=888,sent=888,offset=650,detached=True))
        check_queue(packet,'once',650)
        for data in (dict(sent=887),dict(submitted=889),dict(submitted=888.0),dict(offset=650.0),dict(offset=0),dict(detached=False)):
            with self.assertRaises(ValueError):
                check_queue(dict(packet,egress=dict(packet['egress'],**data)),'once',650)
        with self.assertRaises(ValueError):
            check_queue(dict(packet,turn=dict(outbound=888)),'once',650)
        for update in (dict(pending=False),dict(delivered=888.0),dict(seen=888.0)):
            with self.assertRaises(ValueError):
                check_queue(dict(packet,holds=dict(packet['holds'],**update)),'once',650)
        item['at']=3180
        with self.assertRaises(ValueError):
            check_queue(packet,'once',650)
