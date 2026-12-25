"""The model must be able to produce the advertised 30 Hz pose count."""
from unittest import TestCase

from lite_pose_worker import analysis_samples


class AnalysisLengthTests(TestCase):
    def test_exact_model_last_window_has_enough_frames(self):
        for count in range(1, 901):
            samples = analysis_samples(count)
            frames = int(samples / 16000 * 30)
            available = int((frames / 30 - 1) * 30) + 30
            with self.subTest(count=count):
                self.assertGreaterEqual(frames, count)
                self.assertGreaterEqual(available, count)
                self.assertGreaterEqual(samples, 16000)
                self.assertLessEqual(samples, (max(count, 30)+2)*16000//30 + 1)

    def test_reproduces_1_4_second_roundoff_and_keeps_valid_context(self):
        self.assertEqual(int((42/30-1)*30)+30, 41)
        self.assertEqual(analysis_samples(42), 22934)
        self.assertEqual(analysis_samples(30), 16000)
        self.assertEqual(analysis_samples(60), 32000)
        self.assertEqual(analysis_samples(900), 480000)
        for invalid in (0, -1, 901, 30., None, True):
            with self.assertRaises(ValueError):
                analysis_samples(invalid)
