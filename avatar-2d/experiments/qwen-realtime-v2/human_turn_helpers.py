"""Pure-Python helpers for natural turn handling, voice stop commands, and interruption continuity."""
import re
import time
from wake_gate import WAKE_WORD, wake_question

FILLER_PHRASES = ('嗯，我帮您看一下。', '好，稍等一下。')

_THINK_RE = re.compile(r'<think\b[^>]*>[\s\S]*?(?:</think>|$)', re.IGNORECASE)
_TOOL_XML_RE = re.compile(r'<tool_call\b[^>]*>[\s\S]*?(?:</tool_call>|$)', re.IGNORECASE)
_PRESTART_RE = re.compile(r'</?prestart\b[^>]*>', re.IGNORECASE)
_BRACKET_TAG_RE = re.compile(r'\[\s*(?:gesture|action|motion|emotion|tool|tool_call|function|call)\s*:[^\]]*\]', re.IGNORECASE)

_STOP_CMD_RE = re.compile(
    r'^(?:(?:小[霖林琳麟][\s，,。！!、]*){1,2}|(?:你好|您好|喂|嘿|哎)[\s，,。！!、]+)*'
    r'(?:'
    r'(?:停止回复|停止回答|停止播报|停止说话|停止恢复|停止回父|先停一下|停一下|等一下|打断一下|暂停一下|别说了|不用说了)'
    r'|(?:打断|暂停|停)(?=$|[\s，,。！!？?、：:吧啊呀了呗哈])'
    r')'
    r'(.*)$'
)
_CONTINUE_RE = re.compile(
    r'(?:继续(?:讲|说|聊|介绍)?|接着(?:讲|说|往下)|往下(?:讲|说)|把刚才.*?(?:讲完|说完)|刚才说到哪|没说完)'
)
_FAREWELL_RE = re.compile(
    r'(?:再见|拜拜|先这样|谢谢.*不用了|不用了.*谢谢|没别的问题|没有其他问题|没问题了|退下吧|去休息吧|先休息吧|先聊到这)'
)
_EXEMPT_SHORT = frozenset({
    '你好', '您好', '哈喽', '在吗', '打卡', '签到', '继续', '接着',
    '重说', '再见', '拜拜', '谢谢', '多谢', '展开', '详细',
})
_PUNCT_STRIP_RE = re.compile(r'[\s，,。！!？?、：:；;~～…“”"\'‘’（）()]+')


def strip_control_tags(text: str) -> str:
    value = str(text or '')
    value = _THINK_RE.sub('', value)
    value = _TOOL_XML_RE.sub('', value)
    value = _PRESTART_RE.sub('', value)
    value = _BRACKET_TAG_RE.sub('', value)
    return value


def has_leaked_tool_tag(text: str) -> bool:
    raw = str(text or '')
    if not raw:
        return False
    if _TOOL_XML_RE.search(raw):
        return True
    if re.search(r'\[\s*(?:tool|tool_call|function|call)\s*:', raw, re.IGNORECASE):
        return True
    return 'coordinate_turn' in raw or 'mcp__' in raw


def parse_stop_command(text: str, wake_word: str = WAKE_WORD):
    cleaned = strip_control_tags(text).strip()
    if not cleaned:
        return None
    match = _STOP_CMD_RE.match(cleaned)
    if not match and wake_word:
        after_wake = wake_question(cleaned, wake_word)
        if after_wake:
            match = _STOP_CMD_RE.match(after_wake)
    if not match:
        return None
    rest = match.group(1).strip().lstrip(' ，,。！!？?、：:')
    # Treat trailing modal particles like "停一下吧" as pure stop
    rest_clean = _PUNCT_STRIP_RE.sub('', rest)
    if not rest_clean or re.fullmatch(r'[吧啊呀了呗哈嘛呢哦噢]+', rest_clean):
        return ('stop_only', '')
    if len(rest_clean) >= 2:
        return ('stop_and_ask', rest)
    return ('stop_only', '')


_QUIET_STOPS = frozenset({
    '停止回复', '停止回答', '停止播报', '停止说话', '停止恢复',
    '先停一下', '停一下', '打断一下', '暂停一下', '打断', '暂停', '别说了',
})


def acknowledged_prefix(text, wake_word):
    """Keep only variants of the stop that local ASR already acted upon."""
    parsed = parse_stop_command(text, wake_word)
    if not parsed or parsed[0] != 'stop_and_ask':
        return ()
    source = wake_question(text, wake_word) or text
    clean = _PUNCT_STRIP_RE.sub('', source)
    rest = _PUNCT_STRIP_RE.sub('', parsed[1])
    if not rest or not clean.endswith(rest):
        return ()
    prefix = clean[:-len(rest)]
    return tuple(prefix[:i] for i in range(2, min(len(prefix), 12) + 1)
                 if (match := _STOP_CMD_RE.fullmatch(prefix[:i])) and not match.group(1))


def playback_command(text, wake_word, playing, *, quiet):
    """Return a decision, never forward a transcript as user text to the audio model."""
    clean = _PUNCT_STRIP_RE.sub('', text)
    body = wake_question(text, wake_word)
    command = _PUNCT_STRIP_RE.sub('', body if body is not None else text)
    reference = _PUNCT_STRIP_RE.sub('', playing or '')
    if not clean or clean in reference:
        return None
    if body == '':
        # A wake word alone cannot interrupt. Require a following voiced phrase.
        return 'wake'
    if not command or command in reference:
        return None
    if quiet:
        # An isolated "停", incidental speech, or a quoted example is ambiguous.
        return 'stop' if clean in _QUIET_STOPS else None
    parsed = parse_stop_command(text, wake_word)
    if parsed:
        return 'stop' if parsed[0] == 'stop_only' else 'question'
    return 'question' if body else None


def is_continue_request(text: str) -> bool:
    cleaned = strip_control_tags(text).strip()
    return bool(cleaned and _CONTINUE_RE.search(cleaned))


def is_farewell_utterance(user_text: str, gesture: str = 'idle') -> bool:
    if gesture == 'goodbye-wave':
        return True
    cleaned = _PUNCT_STRIP_RE.sub('', strip_control_tags(user_text))
    if not cleaned or len(cleaned) > 24:
        return False
    if any(skip in cleaned for skip in ('怎么说', '翻译', '什么意思', '怎么写', '为什么')):
        return False
    return bool(_FAREWELL_RE.search(cleaned))


def is_noise_fragment(user_text: str) -> bool:
    cleaned = strip_control_tags(user_text).strip()
    if not cleaned:
        return False
    if parse_stop_command(cleaned) or is_continue_request(cleaned) or is_farewell_utterance(cleaned):
        return False
    core = _PUNCT_STRIP_RE.sub('', cleaned)
    if not core:
        return True
    if core in _EXEMPT_SHORT:
        return False
    if any(q in core for q in ('谁', '啥', '什', '哪', '几', '怎', '吗', '呢', '行不', '多少')):
        return False
    return len(core) <= 2


def split_interrupted_text(full_text: str, played_ms: float, total_ms: float) -> tuple[str, str]:
    cleaned = strip_control_tags(full_text).strip()
    if not cleaned:
        return ('', '')
    if played_ms <= 80:
        return ('', cleaned)
    effective_total = max(float(total_ms or 0.0), len(cleaned) * 190.0, 1.0)
    ratio = min(0.96, max(0.05, float(played_ms) / effective_total))
    if len(cleaned) < 2:
        return (cleaned, '') if ratio >= 0.5 else ('', cleaned)
    raw_idx = max(1, min(len(cleaned) - 1, round(len(cleaned) * ratio)))
    best_idx = raw_idx
    best_dist = 999
    for idx in range(max(1, raw_idx - 8), min(len(cleaned), raw_idx + 9)):
        if cleaned[idx - 1] in '。！？!?；;，、,':
            dist = abs(idx - raw_idx)
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
    return (cleaned[:best_idx].strip(), cleaned[best_idx:].strip())


def build_interrupted_hint(interrupted: dict | None, now: float | None = None) -> str:
    if not isinstance(interrupted, dict):
        return ''
    ts = now if now is not None else time.monotonic()
    if ts - float(interrupted.get('at', 0.0)) >= 180.0:
        return ''
    spoken = str(interrupted.get('spoken') or '').strip()
    unspoken = str(interrupted.get('unspoken') or '').strip()
    if not spoken and not unspoken:
        return ''
    played_s = max(0.0, float(interrupted.get('played_ms', 0.0)) / 1000.0)
    spoken_desc = f'「{spoken}」' if spoken else '“尚未开口”'
    unspoken_tail = unspoken[:220]
    hint = (
        f'【打断上下文状态】你上一轮回答播到约 {played_s:.1f} 秒时被来宾打断；'
        f'实际只播出了：{spoken_desc}；尚未说出的后半段是：「{unspoken_tail}」。'
        '若来宾询问上一轮是否讲完或停在哪里，必须如实回答“刚才还没有讲完”'
        + (f'（停在「{spoken[-18:]}」附近）' if spoken else '（刚刚被打断还没来得及说完）')
        + '；若来宾说“继续讲/接着说”，请直接顺着未说出的后半段自然往下续讲，不要从头重复已经说过的内容；'
        '若来宾切换了新话题，则简短承接并直接回答新问题。'
    )
    return hint
