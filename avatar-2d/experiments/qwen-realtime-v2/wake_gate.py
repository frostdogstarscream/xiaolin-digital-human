"""PCM utterance segmentation and customizable wake-prefix matching; no model/tool side effects."""
import array
import functools
import io
import math
import re
import sys
import wave

WAKE_WORD='小霖小霖'
WELCOME='哎，我在呢。'
WELCOME_RESPONSES=('哎，我在呢。','嗯，您说。','在的，请讲。')
TIMEOUT_SECONDS=30

_STOP_CONFLICT_WORDS=frozenset({
    '停止回复','停止回答','停止播报','停止说话','停止恢复','停止回父',
    '先停一下','停一下','等一下','打断一下','暂停一下','别说了','不用说了',
    '打断','暂停','停','再见','拜拜','继续','继续讲','继续说',
})
_HOMOPHONE_GROUPS=(
    '霖林琳麟临邻','智志治致质知之','慧惠会荟汇','萌盟蒙檬','悦月越跃玥',
    '欣心新馨鑫芯','雅亚娅','娜呐纳','薇微唯维','瑶遥尧姚','安桉',
    '宁凝柠','佳嘉家加伽','宝保饱','贝倍备','范樊梵帆',
)
_CHAR_CLASS_MAP={
    ch:'['+group+']'
    for group in _HOMOPHONE_GROUPS
    for ch in group
}
_WAKE_SPLIT_RE=re.compile(r'[,，/、;；|\n]+')
_TRIM_EDGE_RE=re.compile(r'^[\s"\'“”‘’`~!！?？。.,，、:：;；()（）\[\]]+|[\s"\'“”‘’`~!！?？。.,，、:：;；()（）\[\]]+$')
_VALID_CORE_RE=re.compile(r'[0-9A-Za-z\u4e00-\u9fff]+')
_TOKEN_RE=re.compile(r'[A-Za-z0-9]+|[\u4e00-\u9fff]')

def split_wake_words(wake_word):
    raw=str(wake_word or '')
    parts=[]
    for seg in _WAKE_SPLIT_RE.split(raw):
        cleaned=re.sub(r'\s+',' ',_TRIM_EDGE_RE.sub('',seg)).strip()
        if cleaned:
            parts.append(cleaned)
    return parts

def normalize_wake_word(wake_word):
    if not isinstance(wake_word,str):
        raise ValueError('唤醒词必须为文本')
    raw_parts=[seg.strip() for seg in _WAKE_SPLIT_RE.split(wake_word) if seg.strip()]
    if not 1<=len(raw_parts)<=6:
        raise ValueError('唤醒词需设置 1–6 个别名（可用逗号分隔）')
    cleaned_parts=[]
    seen=set()
    for seg in raw_parts:
        cleaned=re.sub(r'\s+',' ',_TRIM_EDGE_RE.sub('',seg)).strip()
        core=re.sub(r'\s+','',cleaned)
        if not 2<=len(core)<=12:
            raise ValueError('单个唤醒词长度需在 2–12 个字或字母之间')
        if not _VALID_CORE_RE.fullmatch(core):
            raise ValueError('唤醒词仅支持中文、字母、数字和空格')
        low=core.lower()
        if low in _STOP_CONFLICT_WORDS:
            raise ValueError(f'唤醒词“{cleaned}”不能与打断或结束口令冲突')
        if low not in seen:
            seen.add(low)
            cleaned_parts.append(cleaned)
    return '，'.join(cleaned_parts)

def primary_wake_word(wake_word=WAKE_WORD):
    parts=split_wake_words(wake_word)
    return parts[0] if parts else WAKE_WORD

@functools.lru_cache(maxsize=64)
def _compile_wake_regex(normalized_wake):
    branches=[]
    for alias in split_wake_words(normalized_wake):
        tokens=_TOKEN_RE.findall(alias)
        if not tokens:
            continue
        pieces=[]
        for tok in tokens:
            if len(tok)==1 and '\u4e00'<=tok<='\u9fff':
                pieces.append(_CHAR_CLASS_MAP.get(tok,re.escape(tok)))
            else:
                pieces.append(re.escape(tok))
        body=r'[\s，,。！!、·\-]*'.join(pieces)
        if re.fullmatch(r'[A-Za-z0-9]+',tokens[-1]):
            boundary=r'(?=$|[^A-Za-z0-9])'
        else:
            boundary=r'(?=$|[\s，,。！!？?、：:]|[\u4e00-\u9fffA-Za-z0-9])'
        branches.append(body+boundary)
    if not branches:
        return _compile_wake_regex(WAKE_WORD)
    pattern=r'^\s*(?:(?:你好|您好|喂|嘿|嗨)[\s，,！!。、]*)?(?:'+'|'.join(branches)+r')'
    return re.compile(pattern,re.IGNORECASE)

def rms_from_db(db):
    return int(round(32768.0*(10.0**(float(db)/20.0))))

def db_from_rms(rms):
    if rms<=0:return -100.0
    return round(20.0*math.log10(min(32768.0,float(rms))/32768.0),1)

def wake_question(text,wake_word=WAKE_WORD):
    source=str(text or '')
    if not source:
        return None
    try:
        spec=normalize_wake_word(wake_word) if wake_word else WAKE_WORD
    except ValueError:
        spec=WAKE_WORD
    match=_compile_wake_regex(spec).match(source)
    if not match:return None
    return source[match.end():].lstrip(' ，,。！!？?、：:').strip()

def wav_bytes(pcm):
    output=io.BytesIO()
    with wave.open(output,'wb') as audio:
        audio.setnchannels(1);audio.setsampwidth(2);audio.setframerate(16000);audio.writeframes(pcm)
    return output.getvalue()

class PcmTail:
    """Keep the most recent mono 16 kHz PCM16 samples, independent of packet size."""
    def __init__(self, milliseconds):
        self.limit = milliseconds * 32
        self.data = bytearray()

    def append(self, pcm):
        self.data.extend(pcm)
        if len(self.data) > self.limit:
            del self.data[:-self.limit]

    def take(self):
        data = bytes(self.data)
        self.clear()
        return data

    def clear(self):
        self.data.clear()


class WakeBuffer:
    def __init__(self,silence_ms=900,vad_threshold=0.65,listen_db_threshold=-40):
        self.configure(silence_ms,vad_threshold,listen_db_threshold)
        self.reset()
    def configure(self,silence_ms=900,vad_threshold=0.65,listen_db_threshold=-40):
        self.silence_limit=max(0.4,min(2.0,float(silence_ms)/1000.0))
        base_limit=round(0.004+max(0.0,float(vad_threshold)-0.35)*0.022,5)
        self.rms_limit=max(base_limit,rms_from_db(listen_db_threshold)/32768.0)
    def reset(self):
        self.preroll=PcmTail(300);self.parts=[];self.seconds=0.;self.silence=0.;self.speech=0.
    def feed(self,pcm,*,rms=None):
        duration=len(pcm)/32000
        if rms is None:
            samples=array.array('h');samples.frombytes(pcm)
            if sys.byteorder!='little':samples.byteswap()
            rms=math.sqrt(sum(float(x)*x for x in samples)/max(1,len(samples)))
        speaking=rms>=self.rms_limit*32768
        if not self.parts:
            if not speaking:self.preroll.append(pcm);return None
            self.parts=[self.preroll.take(),pcm]
            self.seconds=sum(len(part) for part in self.parts)/32000;self.speech=duration;return None
        self.parts.append(pcm);self.seconds+=duration
        if speaking:self.silence=0.;self.speech+=duration
        else:self.silence+=duration
        if self.seconds>=12 or self.silence+1e-6>=self.silence_limit:
            result=b''.join(self.parts) if self.speech+1e-6>=.2 else None
            self.reset();return result
        return None


class PlaybackCommandBuffer(WakeBuffer):
    """Segment on level, preserve soft syllables. Only explicit commands may stop playback."""
    def reset(self):
        super().reset()
        self.loud_bytes = 0
        self.owner = None

    def feed_command(self, pcm, rms, owner, threshold_db, listen_db):
        if self.owner is not owner:
            self.reset()
            self.owner = owner
        # Track a bounded quiet band. Silence and speech outside a command never
        # change the ordinary microphone or barge-in thresholds.
        floor = min(threshold_db, max(listen_db + 6, threshold_db - 8))
        if rms >= rms_from_db(threshold_db):
            self.loud_bytes += len(pcm)
        loud = self.loud_bytes >= 200 * 32
        phrase = self.feed(pcm, rms=rms if rms >= rms_from_db(floor) else 0)
        return phrase, not loud
