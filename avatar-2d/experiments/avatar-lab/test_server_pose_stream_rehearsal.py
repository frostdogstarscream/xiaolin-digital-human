import asyncio
import unittest

import numpy as np

from server_pose_stream_rehearsal import (alignment, check_fixtures, compare_stream,
                                          diagnostic_pcm, windows)


class ReferenceTests(unittest.TestCase):
    def test_generated_pair_stays_distinct_even_with_long_silence(self):
        for count in (1, 2):
            clip = diagnostic_pcm()*count
            reverse = np.frombuffer(clip, dtype="<i2")[::-1].tobytes()
            check_fixtures(clip, reverse)
            self.assertEqual(sum(n for _, _, n in windows(clip)), (len(clip)*30+31999)//32000)
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                check_fixtures(clip, clip)

    def test_false_cross_talk_due_to_a_partial_signal_and_padding(self):
        a = np.zeros(32000, dtype="<i2")
        a[1400:1800] = np.arange(400)
        b = np.roll(a, 27000)
        self.assertEqual(alignment(a, b)[1], 0)
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            check_fixtures(a.tobytes(), b.tobytes())

    def test_short_malformed_and_silent_pair_never_start_predictions(self):
        clip = diagnostic_pcm()
        for bad in (b"", bytes(32001), b"1"*(32000*8), None, bytes(len(clip))):
            with self.subTest(size=len(bad) if bad else 0):
                with self.assertRaises(ValueError):
                    asyncio.run(compare_stream(None, 4, pair=(clip, bad)))
        with self.assertRaises(ValueError):
            asyncio.run(compare_stream(None, 4, pair=(clip, clip), extended=True))
        with self.assertRaises(ValueError):
            asyncio.run(compare_stream(None, 5))
