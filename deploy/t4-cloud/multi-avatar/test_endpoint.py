import unittest
from probe_first_packet import decision


class EndpointTests(unittest.TestCase):
    def test_ambiguous_or_incomplete(self):
        for text in ('','请问','如果下雨。','关于','请帮我把','明天星期几？','还有'):
            self.assertEqual(decision(text,350),1100)

    def test_inference_is_never_instantaneous(self):
        self.assertEqual(decision('请给我讲个故事。',400),560)
        self.assertEqual(decision('请给我讲个故事。',50),320)
        self.assertEqual(decision('请给我讲个故事。',1500),1100)
