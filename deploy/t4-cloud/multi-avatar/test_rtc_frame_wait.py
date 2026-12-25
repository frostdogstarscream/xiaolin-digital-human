from unittest import TestCase

from rtc_frame_wait import Stream,medians


def frame(n,at,rx=None,display=None):
    return dict(frame=n,presentation_ms=at,received_ms=rx,display_ms=display,decode_ms=2)


def stream(*frames):
    s=Stream()
    for f in frames:
        s.add(f)
    return s


def reconcile(s,ref=None):
    return s.reconcile(dict(overflow='0',frames=str(s.tally['callbacks']),freezes='1',freeze_ms='250'),ref)


class PairTiming(TestCase):
    def test_same_jump_can_have_a_different_outcome(self):
        # Same receive gap. Previous submission 250ms further from its receipt.
        for prev,p,difference,kind in ((301,20,251,'covered_ge220'),(51,270,1,'single_long_ge220')):
            s=stream(frame(1,prev,1),frame(2,321,272))
            e,=s.events
            self.assertEqual((e['present'],e['receive'],e['consumed']),(p,271,difference))
            self.assertEqual(reconcile(s)[kind],1)

    def test_boundaries_and_optional_timing(self):
        for rx,p,kind in [(139,121,'single_long_lt140'),(140,121,'single_long_140_219'),
                          (219,121,'single_long_140_219'),(220,121,'single_long_ge220'),
                          (220,120,'covered_ge220')]:
            s=stream(frame(1,300,0),frame(2,300+p,rx))
            self.assertEqual(reconcile(s)[kind],1)
            self.assertEqual(s.tally['single_long_display_unknown'],int(p>120))
        self.assertEqual(stream(frame(1,300,0),frame(2,420,219)).events,[])

    def test_skipped_callback_does_not_become_a_single_submission(self):
        s=stream(frame(1,100,50),frame(4,400,330),frame(5,600,530))
        totals=reconcile(s)
        self.assertEqual((totals['multi_long'],totals['single_long'],totals['single_ge220']),(1,1,0))
        self.assertEqual(s.events[1]['prior'],'unknown')
        self.assertIsNone(s.events[1]['since_long'])

    def test_missing_and_reversed_timestamps_are_not_estimates(self):
        s=stream(frame(1,100,99),frame(2,260,50),frame(3,440),frame(4,640,590),frame(5,850,900))
        stats=reconcile(s)
        self.assertEqual((stats['reversed_rx'],stats['unknown_rx'],stats['negative_wait']),(1,2,1))
        self.assertEqual((stats['single_long_unknown'],stats['prior_wait_valid']),(3,0))
        self.assertTrue(all(e['consumed']is None for e in s.events))
        self.assertEqual(s.events[-1]['after'],-50)

    def test_resets_clear_links_even_if_the_pair_has_same_sequence_number(self):
        s=stream(frame(1,80,60),frame(2,210,190),frame(2,210,190),frame(1,0,0),frame(2,150,130))
        self.assertEqual((reconcile(s)['resets'],s.segment,len(s.events)),(2,3,2))
        self.assertEqual(s.events[1]['prior_count'],0)
        self.assertIsNone(s.events[1]['since_long'])

    def test_previous_six_intervals_and_one_second(self):
        prefix=[frame(i,500+i*20,i*20)for i in range(7)]
        s=stream(*prefix,frame(7,880,391),frame(8,1880,1391),frame(9,2881,2392))
        self.assertEqual([e['prior']for e in s.events],['clean','signal','signal'])
        self.assertEqual([e['prior_max_rx']for e in s.events],[20,271,1000])
        self.assertEqual((reconcile(s)['recurrent'],s.tally['prior_signal']),(1,2))
        s=stream(*prefix,frame(8,720,660),frame(9,950,900))
        self.assertEqual(s.events[-1]['prior'],'unknown')

    def test_bad_fields_fail_closed(self):
        a,b=frame(1,100,50),frame(2,260,240)
        for args in [dict(skipped=1),dict(present_gap_ms=159),dict(receive_gap_ms=1900),
                     dict(presentation_ms=60),dict(decode_ms=False),dict(received_ms=-1)]:
            with self.assertRaises(ValueError):
                stream(a,dict(b,**args))
        state=stream(a,b)
        valid={k:'' if v is None else str(v) for k,v in state.hist.summary().items()}
        self.assertEqual(reconcile(state,valid)['cadence'],1)
        with self.assertRaises(ValueError):
            reconcile(state,dict(valid,callbacks='12'))
        for args in [dict(overflow='1',frames='2'),dict(overflow='0',frames='3')]:
            with self.assertRaises(ValueError):
                state.reconcile(args,None)
        self.assertTrue(all(v is None for v in medians([]).values()))
