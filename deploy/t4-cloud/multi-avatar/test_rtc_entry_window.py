import unittest

import rtc_entry_window as w


class TestWindowProjection(unittest.TestCase):
    def test_arrival_must_precede_sample_start(self):
        for q in w.CADENCES:
            self.assertEqual(w.checkpoint(239,q),240)
            self.assertEqual(w.checkpoint(240,q),240+q)
            self.assertEqual(w.checkpoint(240+q,q),240+2*q)

    def test_no_new_ordinal_while_check_is_pending(self):
        rows=w.timeline([220,240,260,280,300],20,200,60)
        self.assertEqual([r[3] for r in rows],[300,500,516,532,548])
        self.assertTrue(all(k[2]>k[1] for k in rows))

    def test_late_reply_cannot_authorize(self):
        self.assertEqual(w.timeline([10,90],100,240,60,revoke=300),[])
        rows=w.timeline(list(range(20,801,20)),20,240,0,revoke=380)
        self.assertTrue(all(r[1]<240 for r in rows))
        self.assertEqual(rows[-1][3],400)

    def test_replayed_bound_and_rejection(self):
        row=dict(scenario='flow',period=80,issues=[],ms=20,ticks=list(range(20,3401,20)))
        self.assertEqual(w.bound(row,240,0)['result'],'timing_only')
        self.assertEqual(w.bound(row,400,60)['result'],'capacity')
        self.assertEqual(w.bound(row,200,180)['result'],'first_read')
        row['issues']=['flow']
        with self.assertRaises(ValueError):
            w.bound(row,240,60)

    def test_cut_order_and_rounded_ties(self):
        x=w.observed(dict(cut=40,beforeCut=1,ticks=[10,30,40,55],
                          deliveries=[[0,39],[1,40],[2,65],[3,87]]))
        self.assertEqual(x,dict(delivered_after=3,captured_after=1,tied=1,newest_capture_ms=15))

    def test_bad_trace_is_not_repaired(self):
        for seq in ([10,9],[None],[0,True],[-1],[0]*171):
            with self.assertRaises(ValueError):
                w.timeline(seq,20,240,0)


if __name__=='__main__':
    unittest.main()
