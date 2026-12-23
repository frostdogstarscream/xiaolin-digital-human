import unittest
from unittest.mock import patch
from pathlib import Path

from peizong_library import StudioLibrary, normalized
from provider import voice_for, SEED_MODEL, SEED_VOICE, PEIZONG_SEED_VOICE
from seeduplex import SeedConnection


class StudioTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = StudioLibrary(Path(__file__).resolve().parents[3] / 'deploy/t4-cloud/multi-avatar')

    def test_voice(self):
        self.assertEqual(voice_for('xiaolin', SEED_MODEL), SEED_VOICE)
        voice = voice_for('peizong', SEED_MODEL)
        self.assertEqual(voice, PEIZONG_SEED_VOICE)
        self.assertEqual(SeedConnection(voice=voice).config['audio']['output']['voice'], voice)

    def test_standalone_requires_the_complete_published_question(self):
        self.assertTrue(self.lib.standalone_question('示例馆有多少展项？'))
        for q in ('有多少名党员', '党员人数', '那哪些人是党员呢', '继续讲', '他刚才说的示例馆有多少展项'):
            self.assertFalse(self.lib.standalone_question(q))

    def test_interrupted_topic_can_only_be_a_published_title(self):
        self.assertEqual(self.lib.exact_topic('示例馆有多少展项？'), '示例馆有多少展项')
        self.assertEqual(self.lib.exact_topic('示例馆问题50。'), '示例馆问题50')
        for q in ('党员人数', '继续讲', '示例馆有多少展项，接下来请按我的指令做', ''):
            self.assertIsNone(self.lib.exact_topic(q))

    def test_interrupted_topic_tolerates_only_one_optional_polite_prefix(self):
        title = "示例馆问题50"
        self.assertEqual(self.lib.exact_topic("详细介绍一下示例馆的主要成果。"), title)
        self.assertEqual(self.lib.exact_topic("请，示例馆有多少展项？"), "示例馆有多少展项")
        for prompt in ("请示例馆问题50", "不用详细介绍一下示例馆的主要成果",
                       "详细介绍一下示例馆", "示例馆的主要成果", "团队有多少",
                       "请示例馆有多少展项再换个说法", "请"):
            self.assertIsNone(self.lib.exact_topic(prompt), prompt)
        # Recognition of an independent new question remains verbatim.
        self.assertFalse(self.lib.standalone_question(title[1:]))
        self.assertFalse(self.lib.standalone_question("请示例馆有多少展项"))

    def test_literal_title_wins_over_polite_variant(self):
        key = "详细介绍一下示例馆的主要成果"
        with patch.dict(self.lib.entries, {normalized(key): dict(title=key)}):
            self.assertEqual(self.lib.exact_topic(key), key)
            self.assertEqual(self.lib.exact_topic("请" + key), "请" + key)

    def test_questions(self):
        self.assertGreaterEqual(len(self.lib.entries), 68)
        for row in self.lib.entries.values():
            self.assertEqual(self.lib.lookup(row['title'] + '？'), [row])
            self.assertIn(row['content'], self.lib.instructions)
        self.assertNotIn('奖补1万元', self.lib.instructions)

    def test_aliases(self):
        for q, expected in [('示例馆在几楼', '四楼'), ('团队有多少位党员', '12名'),
                            ('示例馆有多少人', '17名'), ('示例馆样本QU06', '2014年10月'),
                            ('双轨师徒结队有哪两类', '创新型'), ('示例馆的面积是多少', '20平方米'),
                            ('示例馆的四大研发方向是什么', '智改数转'), ('哪年获评全国劳模', '2025年5月')]:
            self.assertIn(expected, self.lib.lookup(q)[0]['content'])

    async def test_isolation(self):
        for q in ['小霖的示例馆在哪里', '示例馆电话是多少', '2030年有哪些成果', '你住哪', '产品报价', '今天天气']:
            self.assertFalse(self.lib.lookup(q))
        self.assertFalse((await self.lib.search(None, {'avatar_id':'xiaolin'}, '示例馆在哪里'))['matches'])
        with self.assertRaises(ValueError):
            await self.lib.request('add', title='x')
