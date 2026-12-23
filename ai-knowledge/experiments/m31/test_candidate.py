"""Offline checks for the second M3.1 configuration."""
import unittest
from types import SimpleNamespace
from stream import Stream
import m31_runtime as runtime
from guard import missing_contact


class ContactTests(unittest.TestCase):
    def test_missing(self):
        self.assertTrue(missing_contact("联系电话是多少？",[dict(content="创建于2014年10月")]))
        self.assertTrue(missing_contact("手机号码？",[]))

    def test_supported(self):
        self.assertFalse(missing_contact("电话？",[dict(content="联系电话 000-00000000")]))
        self.assertFalse(missing_contact("团队人数？",[]))


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.parts = []
        self.job = dict(delta_count=0)
        self.plans = []
        self.session = SimpleNamespace(
            turn={}, enqueue=lambda job, chunk, end: self.parts.append(chunk),
            finish_audio=lambda job: self.parts.append(job['pending']))
        self.stream = Stream(self.session, self.session.turn, self.job, lambda: self.plans.append(True))

    def test_exact_samples(self):
        data = bytes(range(256))*155
        for off in range(0,len(data),1234):
            self.stream(data[off:off+1234])
        self.stream.finish(data)
        self.assertEqual(b''.join(self.parts),data)
        self.assertEqual(self.job['audio_bytes'],len(data))
        self.assertEqual(len(self.plans),1)
        self.assertTrue(0<len(self.parts[-1])<=3200)

    def test_no_early_start(self):
        self.stream(bytes(15998))
        self.assertFalse(self.parts)
        self.assertFalse(self.plans)

    def test_cancel(self):
        self.stream(bytes(15998))
        self.session.turn['cancelled']=True
        self.stream(bytes(16000))
        self.assertFalse(self.parts)

    def test_stale(self):
        self.session.turn={}
        self.stream(bytes(16000))
        self.assertFalse(self.parts)

    def test_truncated(self):
        self.stream(bytes(18000))
        with self.assertRaises(ValueError):
            self.stream.finish(bytes(17000))


class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_version(self):
        runtime.clips.clear()
        async def fake(*args,**kwargs):
            return b'pcm'
        row=dict(id="x",version=1)
        async def hit(text="reply",route="faq"):
            return (await runtime.audio(text,dict(route=route,matches=[row]),fake))[1]
        self.assertFalse(await hit())
        self.assertTrue(await hit())
        self.assertFalse(await hit("changed"))
        row["version"]=2
        self.assertFalse(await hit())
        self.assertFalse(await hit(route="hybrid"))
        self.assertFalse(await hit(route="hybrid"))
