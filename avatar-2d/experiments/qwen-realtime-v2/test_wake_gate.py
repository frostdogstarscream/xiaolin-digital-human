import math,struct,unittest
from wake_gate import WakeBuffer,normalize_wake_word,primary_wake_word,wake_question,wav_bytes
import io,wave

class WakeTests(unittest.TestCase):
    def test_prefix_and_homophones(self):
        for text in ['小霖小霖，我要打卡。','小林，小林，我要打卡。','你好，小琳小琳，我要打卡。']:
            self.assertEqual(wake_question(text),'我要打卡。')
    def test_word_only(self):
        self.assertEqual(wake_question('小霖小霖。'),'')
    def test_not_a_wake_prefix(self):
        for text in ['我要打卡','唤醒词是不是小霖小霖','请不要说小霖小霖','我叫小林','小霖']:
            self.assertIsNone(wake_question(text))
    def test_custom_wake_word_homophones_aliases_and_english(self):
        spec=normalize_wake_word('小智小智，数字管家，Hi Xiaolin')
        self.assertEqual(spec,'小智小智，数字管家，Hi Xiaolin')
        self.assertEqual(primary_wake_word(spec),'小智小智')
        self.assertEqual(wake_question('小志小志，今天天气怎么样？',spec),'今天天气怎么样？')
        self.assertEqual(wake_question('你好，数字管家，介绍一下项目。',spec),'介绍一下项目。')
        self.assertEqual(wake_question('hi xiaolin, tell me a joke',spec),'tell me a joke')
        self.assertIsNone(wake_question('小霖小霖，你好',spec))
        self.assertIsNone(wake_question('我认识小智小智',spec))
        self.assertIsNone(wake_question('Hi Xiaolin123',spec))
    def test_custom_wake_word_validation(self):
        for bad in ('','呀','太长了一二三四五六七八九十甲乙','停止回复','小霖*小霖','a,b,c,d,e,f,g'):
            with self.assertRaises(ValueError):
                normalize_wake_word(bad)
    def test_silence_never_recognized(self):
        buffer=WakeBuffer()
        for _ in range(200):self.assertIsNone(buffer.feed(bytes(3200)))
    def test_one_utterance_and_reset(self):
        buffer=WakeBuffer();tone=b''.join(struct.pack('<h',int(4000*math.sin(i*2*math.pi*400/16000))) for i in range(1600))
        for _ in range(10):self.assertIsNone(buffer.feed(tone))
        outputs=[buffer.feed(bytes(3200)) for _ in range(10)];self.assertEqual(sum(bool(x) for x in outputs),1)
        with wave.open(io.BytesIO(wav_bytes(next(x for x in outputs if x))),'rb') as audio:self.assertEqual((audio.getframerate(),audio.getnchannels(),audio.getsampwidth()),(16000,1,2))
    def test_short_noise_discarded(self):
        buffer=WakeBuffer();self.assertIsNone(buffer.feed(struct.pack('<h',3000)*1600))
        self.assertTrue(all(buffer.feed(bytes(3200)) is None for _ in range(10)))

if __name__=='__main__':unittest.main()
