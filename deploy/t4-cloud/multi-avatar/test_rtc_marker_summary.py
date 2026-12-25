import unittest
from rtc_marker_summary import DELTA, NAMES, summarize


def pair(frame, *times):
    row = dict(frame=frame, steps=1, slot='private', status='measured', late=0, sequence_gaps=0,
               pauses=0, queue_tail_ms=0, shape_tail_ms=0, large=int(times[-1] >= 140))
    for k, x in zip(NAMES, times):
        row[k + '_ms'] = x
    for k, a, b in zip(DELTA, times, times[1:]):
        row[k + '_delta_ms'] = b - a
    return row


class MarkerSummaryTests(unittest.TestCase):
    def test_recovery_and_multiple_crossings(self):
        r, details = summarize([pair(10, 150, 130, 130, 140, 141),
                                pair(11, 20, 20, 280, 279, 60),
                                pair(12, 30, 40, 320, 315, 313),
                                pair(13, 20, 20, 20, 20, 140)])
        self.assertEqual([d['first'] for d in details], ['arrival', 'write', 'present'])
        self.assertEqual((r['recrossed'], r['shorter_at_end'], r['write_large']), (1, 1, 2))
        self.assertEqual(r['large_median_queue_delta_ms'], 0)
        self.assertNotIn('private', repr(details))

    def test_exclusions_cannot_be_misclassified(self):
        r, details = summarize([dict(frame=20, steps=2, slot='Q', status='skipped_callback',
                                     large=1, present_ms=230),
                                dict(frame=21, steps=1, slot='Q', status='source_jump',
                                     large=1, present_ms=147)])
        self.assertEqual((r['large'], r['measured_large'], r['source_jump_large']), (2, 0, 1))
        self.assertEqual(details, [])
        self.assertIsNone(r['large_median_present_ms'])

    def test_damaged_evidence(self):
        first, second = [pair(i, 20, 20, 22, 20, 141) for i in (11, 12)]
        for change in (dict(frame=14), dict(slot='else'), dict(status='unknown'),
                       dict(post_write_delta_ms=10), dict(sequence_gaps=1), dict(large=0),
                       dict(shaping_delta_ms=float('nan')), dict(present_ms=-1),
                       dict(pauses=-1), dict(shape_tail_ms='private')):
            with self.assertRaises(ValueError):
                summarize([first, dict(second, **change)])
