import asyncio
import unittest
from pathlib import Path

from rtc_reader_control import payloads, sizes, trial, summary, LIMITS
from rtc_trial_sequences import TurnFrames


class ReaderControl(unittest.TestCase):
    def test_sealed_trace(self):
        table = Path(__file__).resolve().parents[3]/'docs/rtc-b415/p4main68/paired.csv'
        source = sizes(table)
        self.assertEqual([sum(source[k]) for k in 'AB'], [6025632, 5151238])
        for frames in source.values():
            self.assertEqual(len(frames), 312)
            self.assertEqual(frames[:156], frames[156:])
            counts = TurnFrames()
            for data in payloads(frames):
                counts.feed(data)
            [stream] = counts.streams.values()
            self.assertEqual(stream.missing, 0)
            self.assertEqual(stream.late, 0)
            self.assertFalse(counts.buffer)
        with self.assertRaises(ValueError):
            sizes(Path(__file__))

    def test_no_unbounded_source(self):
        for frames in ([], [False], [0], [-2], [65537], [1]*313):
            with self.subTest(frames=len(frames)), self.assertRaises(ValueError):
                payloads(frames)

    def test_both_readers_close_and_preserve_bytes(self):
        lengths = [1100, 25000, 14000, 16000]
        for limit in LIMITS:
            run = asyncio.run(asyncio.wait_for(trial(lengths, 'rate_only', limit), 4))
            row = summary(run, lengths, 'rate_only', limit)
            self.assertEqual(row['frames'], 4)
            self.assertEqual(row['missing'], 0)
            self.assertNotIn('port', run['wire'])
            for target, field, bad in [('wire','drained',0),('pressure','limit',1),
                                       ('pressure','missing',1),('pressure','pending',1),
                                       ('wire','closed',False), ('wire','stop_reason','error')]:
                altered = {**run,target:{**run[target],field:bad}}
                with self.subTest(field=field), self.assertRaises(ValueError):
                    summary(altered,lengths,'rate_only',limit)
            run['samples'][1][3] = 0
            with self.assertRaises(ValueError):
                summary(run,lengths,'rate_only',limit)
