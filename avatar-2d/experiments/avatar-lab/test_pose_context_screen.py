"""Check the offline screen without loading vendor weights or running a provider."""
import math
from pathlib import Path
import tempfile
import unittest

import numpy as np

from pose_context_screen import CONTEXT, FIRST, compare, inputs, result_shapes, screen


def estimate(n):
    return dict(frames=[[0.]*32 for _ in range(math.ceil(n*30/16000))], elapsed_ms=7.5)


class WindowTests(unittest.TestCase):
    def test_mouth_and_smile_independent_saturation(self):
        reply = estimate(38400)
        for i, value in ((24, .3), (25, .4), (14, .9), (15, .9)):
            reply["frames"][0][i] = value
        actual = result_shapes(reply, 38400)
        self.assertEqual(actual.shape, (72, 2))
        np.testing.assert_allclose(actual[0], [.5, 1.])
        np.testing.assert_equal(actual[1:], 0.)

    def test_invalid_projections_are_errors(self):
        for key, value in (("elapsed_ms", -1), ("elapsed_ms", math.inf),
                           ("frames", [[0.]*32]*71), ("frames", [[0.]*33]*72),
                           ("frames", [[math.nan]*32]*72)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                result_shapes({**estimate(38400), key: value}, 38400)
        with self.assertRaises(ValueError):
            result_shapes(estimate(16000), 16000)

    def test_ignore_future_and_mark_constant_undefined(self):
        ref = np.zeros((FIRST+6, 2))
        ref[:FIRST, 0] = np.linspace(0., 1., FIRST)
        ref[FIRST:] = 1
        first = ref[:FIRST].copy()
        first[-1, 1] = .18
        result = compare(first, ref)
        self.assertEqual(result['mouth_corr'], 1.)
        self.assertIsNone(result['smile_corr'])
        self.assertEqual(result['mouth_max'], 0.)
        self.assertEqual(result['smile_mae'], .005)
        self.assertEqual(result['smile_boundary'], .18)

    def test_short_or_nonfinite_reference(self):
        first = np.zeros((FIRST, 2))
        for ref in (first, np.zeros((FIRST+1, 1)), np.full((FIRST+1, 2), math.inf)):
            with self.assertRaises(ValueError):
                compare(first, ref)

    def test_fixture_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "unit.pcm"
            for raw in (bytes(80000), b"A"*76800, b"A"*80001, b"A"*224002):
                fixture.write_bytes(raw)
                with self.assertRaises(ValueError):
                    inputs([fixture])
            fixture.write_bytes(b"ab"*42000)
            with self.assertRaises(ValueError):
                inputs([fixture, fixture])
            self.assertEqual(len(inputs([fixture])), 5)


class ScreenTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_pass_has_own_full_reference_and_reversed_order(self):
        calls = []
        class Worker:
            async def predict(self, raw):
                calls.append(len(raw)//2)
                return estimate(calls[-1])

        rows = await screen(Worker(), [b"ab"*40101, b"cd"*60102])
        durations = [19200 + ms*16 for ms in CONTEXT]
        self.assertEqual(calls, [40101, *durations, 60102, *durations,
                                 60102, *durations[::-1], 40101, *durations[::-1]])
        self.assertEqual(len(rows), 36)
        self.assertEqual(len({(r["clip"], r["repeat"], r["context_ms"]) for r in rows}), 36)
        self.assertTrue(all(r['mouth_mae'] == 0. and 'frames' not in r for r in rows))
