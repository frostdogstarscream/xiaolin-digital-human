import unittest

from rtc_pressure_events import classify


def seq(*items):
    return [dict(elapsed_ms=ms,paused=paused,missing=missing,stops=stops,inbound=10,readout=3,buffered=7)
            for ms,paused,missing,stops in items]


class ReaderEvents(unittest.TestCase):
    def test_first_stop_cannot_cause_a_gap_in_its_own_buffer(self):
        totals,changes=classify(seq((1,0,3,0),(10,1,7,1),(200,0,7,1),
                                    (300,0,15,1),(301,1,18,2),(400,1,18,2)))
        self.assertEqual(totals['first_observation'],'before_pause')
        self.assertEqual(totals['before_pause'],3)
        self.assertEqual(totals['first_pause_same_call'],4)
        self.assertEqual(totals['after_resume_100ms'],8)
        self.assertEqual(totals['after_resume_later'],3)
        self.assertEqual(totals['pending'],1)
        self.assertEqual(totals['ended_ms'],190)
        self.assertEqual(changes[-1]['after_resume_ms'],101)
        self.assertTrue(changes[-1]['new_pause'])

    def test_order_with_equal_rounded_times_and_unexpected_increase(self):
        result,events=classify(seq((18,1,0,1),(18,1,2,1),(18,0,2,1),(18,0,3,1)))
        self.assertEqual(result['while_paused'],2)
        self.assertEqual(events[1]['after_resume_ms'],0)
        self.assertEqual(events[1]['prior_stops'],1)
        self.assertEqual(classify(seq((500,0,0,0)))[0]['first_observation'],'no_gap')

    def test_incomplete_transitions_and_counter_regressions(self):
        for extra in ((101,0,3,1),(101,0,1,0),(80,0,2,0),(101,1,2,0)):
            with self.assertRaises(ValueError):
                classify(seq((100,0,2,0),extra))
