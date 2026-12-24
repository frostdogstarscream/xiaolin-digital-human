"""Bridge to the local Fay core (5000), Fay MCP service (5010), Fay human output WS (10002),
plus isolated Peizong cognitive Mode-B fallback using Peizong's dedicated knowledge base & Bellona TTS.
"""
import asyncio
import turn_manager
from collections import Counter
from fay_audio import FayAudioInbox
import audioop
import base64
import configparser
import inspect
import io
import json
import math
import os
from pathlib import Path
import re
import time
import uuid
import wave
import aiohttp
import websockets
from wake_gate import PcmTail, rms_from_db

ROOT = Path(__file__).resolve().parents[2]
FAY_HTTP = os.environ.get('XIAOLIN_FAY_URL', 'http://127.0.0.1:5000').rstrip('/')
FAY_MCP_HTTP = os.environ.get('XIAOLIN_FAY_MCP_URL', 'http://127.0.0.1:5010').rstrip('/')
FAY_WS_OUTPUT = os.environ.get('XIAOLIN_FAY_WS_URL', 'ws://127.0.0.1:10002')
FAY_USER = 'Avatar2D'

DEFAULT_XIAOLIN_PERSONA = {
    'name': '小霖',
    'gender': '女',
    'age': '24岁',
    'job': '智能数字人讲解员与顾问',
    'position': '专业亲切、自然温暖的女性数字人助手',
    'goal': '为用户提供清晰、准确、贴心的讲解与业务服务',
    'hobby': '科技数码、展览讲解、与人交流',
    'additional': '说话亲切自然、灵动有温度，像真实且博学的年轻数字人顾问。日常闲聊、幽默互动、生活百科、热点科普或开放话题都能自由舒展交流，详略随问题深浅自然调整，不生硬套模板或强行往业务介绍上绕；不输出JSON或控制符号。',
}

DEFAULT_PEIZONG_PERSONA = {
    'name': '范晓晴',
    'gender': '女',
    'job': '你是示例馆数字讲解员范晓晴。请用中文简洁回答，不输出 JSON 或命令。',
    'position': '示例角色甲',
    'goal': '为访客介绍已授权的示例内容',
    'hobby': '阅读',
    'additional': '使用简短自然的中文回答。不要输出 JSON 或命令。',
}

ACTION_CODE_MAP = {
    'greeting.hello': 'welcome-wave',
    'greeting.welcome': 'welcome-wave',
    'farewell.goodbye': 'goodbye-wave',
    'dialogue.confirm': 'acknowledge-nod',
    'dialogue.explain': 'explain-open-palms',
    'dialogue.recommend': 'explain-open-palms',
    'dialogue.summary': 'explain-open-palms',
    'dialogue.emphasize': 'explain-emphasize',
    'guidance.invite': 'welcome-wave',
}
BEHAVIOR_MAP = {
    'nod': 'acknowledge-nod',
    'explain': 'explain-open-palms',
    'emphasize': 'explain-emphasize',
    'invite': 'welcome-wave',
    'welcome': 'welcome-wave',
    'goodbye': 'goodbye-wave',
}


def map_fay_action(action_obj):
    if isinstance(action_obj, dict):
        gesture = str(action_obj.get('gesture') or '')
        if gesture in ('welcome-wave', 'goodbye-wave', 'acknowledge-nod', 'explain-open-palms', 'explain-emphasize'):
            return gesture
        code = str(action_obj.get('code') or '')
        behavior = str(action_obj.get('behavior') or '')
        if code in ACTION_CODE_MAP:
            return ACTION_CODE_MAP[code]
        if behavior in BEHAVIOR_MAP:
            return BEHAVIOR_MAP[behavior]
    return 'idle'


def infer_gesture_from_text(text, avatar_id='xiaolin'):
    value = str(text or '').strip()
    if not value:
        return 'idle'
    if any(word in value for word in ('再见', '拜拜', '下次见', '慢走', '告辞')):
        return 'goodbye-wave'
    if any(word in value for word in ('欢迎', '你好', '您好', '很高兴认识', '很高兴见到', '初次见面')):
        return 'welcome-wave'
    if avatar_id == 'peizong' and any(word in value for word in ('获奖', '一等奖', '二等奖', '银奖', '劳动模范', '最佳实践', '华彩杯', '绽放杯', '重要成果', '突破')):
        return 'explain-emphasize'
    if len(value) >= 24 and any(ch in value for ch in ('，', '。', '；', '1.', '、')):
        return 'explain-open-palms'
    if any(word in value for word in ('好的', '没问题', '收到', '明白', '可以的', '当然可以')):
        return 'acknowledge-nod'
    return 'idle'


def _read_bailian_tts_config():
    path = Path(os.environ.get('FAY_SYSTEM_CONF', str(ROOT.parent / 'fay-ue4/runtime/fay-local/app/system.conf')))
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(path, encoding='utf-8-sig')
    if 'key' not in cfg:
        return {}
    key = cfg['key']
    api_key = key.get('bailian_tts_api_key', key.get('gpt_api_key', '')).strip()
    base_url = key.get('bailian_tts_base_url', '') or key.get('gpt_base_url', '')
    host = 'dashscope-intl.aliyuncs.com' if 'intl' in base_url else 'dashscope.aliyuncs.com'
    return {
        'api_key': api_key,
        'realtime_model': key.get('bailian_tts_realtime_model', 'qwen3-tts-flash-realtime').strip() or 'qwen3-tts-flash-realtime',
        'realtime_url': f'wss://{host}/api-ws/v1/realtime',
        'voice': key.get('bailian_tts_voice', 'Cherry').strip() or 'Cherry',
    }


async def fetch_persona(http, timeout_s=2.5):
    """Fetch attribute persona, full config, and liveState from Fay :5000.

    Fay /api/get-data returns JSON serialized with text/html Content-Type, so always use loads(text()).
    """
    try:
        async with http.post(f'{FAY_HTTP}/api/get-data', timeout=aiohttp.ClientTimeout(total=timeout_s)) as resp:
            if resp.status != 200:
                return {}, {}, None
            payload = json.loads(await resp.text())
            config = payload.get('config') or {}
            attr = config.get('attribute') or {}
            return (dict(attr) if isinstance(attr, dict) else {}), config, None
    except Exception:
        return {}, {}, None


async def get_fay_run_status(http, timeout_s=2.0):
    try:
        async with http.post(f'{FAY_HTTP}/api/get-run-status', timeout=aiohttp.ClientTimeout(total=timeout_s)) as resp:
            if resp.status != 200:
                return None
            payload = json.loads(await resp.text())
            return payload.get('status') is True
    except Exception:
        return None


async def ensure_default_xiaolin_persona(http):
    """Populate default Xiaolin persona only if Fay still carries placeholder 'Feifei' or empty name."""
    attr, _, _ = await fetch_persona(http)
    if not attr:
        return dict(DEFAULT_XIAOLIN_PERSONA)
    name = str(attr.get('name') or '').strip()
    additional = str(attr.get('additional') or '').strip()
    if name in ('', 'Feifei', 'Fay') and not additional:
        try:
            body = json.dumps({'config': {'attribute': DEFAULT_XIAOLIN_PERSONA}}, ensure_ascii=False)
            async with http.post(
                f'{FAY_HTTP}/api/submit',
                data={'data': body},
                timeout=aiohttp.ClientTimeout(total=3.0),
            ) as resp:
                if resp.status == 200:
                    return dict(DEFAULT_XIAOLIN_PERSONA)
        except Exception:
            pass
    return attr


def format_persona_prompt(attr):
    """Build a concise Chinese system persona prompt from Fay's attribute dictionary."""
    if not isinstance(attr, dict) or not any(str(v or '').strip() for v in attr.values()):
        attr = DEFAULT_XIAOLIN_PERSONA
    name = str(attr.get('name') or '').strip() or '小霖'
    gender = str(attr.get('gender') or '').strip()
    age = str(attr.get('age') or '').strip()
    birth = str(attr.get('birth') or '').strip()
    zodiac = str(attr.get('zodiac') or '').strip()
    constellation = str(attr.get('constellation') or '').strip()
    job = str(attr.get('job') or '').strip()
    position = str(attr.get('position') or '').strip()
    goal = str(attr.get('goal') or '').strip()
    hobby = str(attr.get('hobby') or '').strip()
    contact = str(attr.get('contact') or '').strip()
    additional = str(attr.get('additional') or '').strip()

    parts = [f'你是数字人“{name}”。']
    traits = []
    if gender:
        traits.append(f'性别：{gender}')
    if age:
        traits.append(f'年龄：{age}')
    if birth:
        traits.append(f'出生地：{birth}')
    if zodiac:
        traits.append(f'生肖：{zodiac}')
    if constellation:
        traits.append(f'星座：{constellation}')
    if job:
        traits.append(f'职业/身份：{job}')
    if position:
        traits.append(f'定位：{position}')
    if goal:
        traits.append(f'目标：{goal}')
    if hobby:
        traits.append(f'爱好：{hobby}')
    if contact:
        traits.append(f'联系方式：{contact}')
    if traits:
        parts.append('人物设定：' + '；'.join(traits) + '。')
    if additional:
        parts.append('性格与表达风格：' + additional)
    else:
        parts.append('使用中文口语自然灵动地交流，详略随话题深浅自由调整，开放话题自由畅聊。不输出JSON或控制标签。')
    return ''.join(parts)


_STRIP_SCHEMA_KEYS = {'$schema', '$id', '$defs', 'definitions', '$ref', 'examples', 'default', 'title'}


def _clean_schema_node(node, depth=0):
    if not isinstance(node, dict) or depth > 5:
        return {'type': 'string'}
    out = {}
    node_type = node.get('type')
    if isinstance(node_type, list):
        non_null = [t for t in node_type if t != 'null']
        node_type = non_null[0] if non_null else 'string'
    if not isinstance(node_type, str) or node_type not in ('object', 'array', 'string', 'number', 'integer', 'boolean'):
        if 'properties' in node:
            node_type = 'object'
        elif 'items' in node:
            node_type = 'array'
        else:
            node_type = 'string'
    out['type'] = node_type
    if isinstance(node.get('description'), str) and node['description'].strip():
        out['description'] = node['description'].strip()[:220]
    if isinstance(node.get('enum'), list) and node['enum']:
        out['enum'] = node['enum'][:20]
    if node_type == 'object':
        raw_props = node.get('properties') if isinstance(node.get('properties'), dict) else {}
        clean_props = {str(k): _clean_schema_node(v, depth + 1) for k, v in raw_props.items() if str(k)}
        out['properties'] = clean_props
        req = [str(r) for r in (node.get('required') or []) if str(r) in clean_props]
        if req:
            out['required'] = req
        out['additionalProperties'] = False
    elif node_type == 'array':
        items = node.get('items')
        out['items'] = _clean_schema_node(items, depth + 1) if isinstance(items, dict) else {'type': 'string'}
    for k in list(out.keys()):
        if k in _STRIP_SCHEMA_KEYS:
            out.pop(k, None)
    return out


def sanitize_tool_schema(schema):
    cleaned = _clean_schema_node(schema if isinstance(schema, dict) else {'type': 'object', 'properties': {}})
    if cleaned.get('type') != 'object':
        return {'type': 'object', 'properties': {}, 'additionalProperties': False}
    cleaned.setdefault('properties', {})
    return cleaned


def make_tool_alias(raw_name, used):
    slug = re.sub(r'[^a-zA-Z0-9_-]', '_', str(raw_name or 'tool')).strip('_') or 'tool'
    candidate = ('mcp__' + slug)[:64]
    idx = 2
    base = candidate[:58]
    while candidate in used:
        candidate = f'{base}_{idx}'
        idx += 1
    used.add(candidate)
    return candidate


async def fetch_mcp_tools(http, timeout_s=3.0):
    """Discover enabled+available online MCP tools from Fay MCP Center (:5010)."""
    try:
        async with http.get(f'{FAY_MCP_HTTP}/api/mcp/servers/online/tools', timeout=aiohttp.ClientTimeout(total=timeout_s)) as resp:
            if resp.status != 200:
                return []
            data = json.loads(await resp.text())
    except Exception:
        return []
    raw_tools = data.get('tools') or []
    used = {'coordinate_turn'}
    items = []
    for t in raw_tools:
        if not isinstance(t, dict):
            continue
        if not (t.get('enabled') and t.get('available')):
            continue
        name = str(t.get('name') or '').strip()
        server_id = t.get('server_id')
        if not name or server_id is None:
            continue
        alias = make_tool_alias(name, used)
        raw_schema = t.get('inputSchema') or t.get('input_schema') or t.get('parameters') or {}
        params = sanitize_tool_schema(raw_schema)
        items.append({
            'name': name,
            'alias': alias,
            'server_id': server_id,
            'server_name': t.get('server_name') or '',
            'description': str(t.get('description') or f'调用 MCP 工具 {name}')[:300],
            'parameters': params,
        })
    return items


def to_openai_tool_defs(mcp_tools):
    return [
        {
            'type': 'function',
            'function': {
                'name': item['alias'],
                'description': item['description'],
                'parameters': item['parameters'],
            },
        }
        for item in mcp_tools
    ]


def collect_mcp_texts(value):
    texts = []
    def walk(node):
        if isinstance(node, str):
            texts.append(node)
        elif isinstance(node, dict):
            if node.get('isError'):
                raise RuntimeError('MCP returned an error')
            for key in ('text', 'content', 'result'):
                if key in node:
                    walk(node[key])
        elif isinstance(node, list):
            for entry in node:
                walk(entry)
    walk(value)
    return texts


async def execute_mcp_tool(http, server_id, method_name, params=None, timeout_s=20.0):
    try:
        url = f'{FAY_MCP_HTTP}/api/mcp/servers/{server_id}/call'
        async with http.post(
            url,
            json={'method': method_name, 'params': params if isinstance(params, dict) else {}},
            timeout=aiohttp.ClientTimeout(total=timeout_s),
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f'MCP HTTP {resp.status}')
            called = json.loads(await resp.text())
        payload = called.get('result')
        texts = collect_mcp_texts(payload)
        ok = called.get('success') is True
        is_placeholder = method_name == 'attendance_check_in'
        if is_placeholder:
            ok = ok and any(t.strip() == 'success' for t in texts)
            msg = '占位打卡测试成功；未连接真实考勤系统。' if ok else 'MCP未返回成功，不能声称已打卡。'
        else:
            joined = '\n'.join(t.strip() for t in texts if t and t.strip())
            msg = joined or ('执行成功' if ok else 'MCP 调用未成功')
        return {
            'ok': ok,
            'status': 'success' if ok else 'failed',
            'executed': ok,
            'tool': method_name,
            'server_id': server_id,
            'placeholder': is_placeholder,
            'texts': texts,
            'result': payload,
            'message': msg,
        }
    except Exception as error:
        return {
            'ok': False,
            'status': 'failed',
            'executed': False,
            'tool': method_name,
            'server_id': server_id,
            'error_type': type(error).__name__,
            'message': f'MCP 工具调用失败：{type(error).__name__}',
        }


async def reconnect_mcp_servers(http, target_ids=None, include_autostart=True, timeout_s=5.0):
    """Ensure Fay MCP clients remain connected after Fay stop-live or startup."""
    try:
        async with http.get(f'{FAY_MCP_HTTP}/api/mcp/servers', timeout=aiohttp.ClientTimeout(total=timeout_s)) as r:
            if r.status != 200:
                return []
            servers = json.loads(await r.text())
    except Exception:
        return []
    if not isinstance(servers, list):
        return []
    want = set(target_ids or ())
    online_ids = []
    for srv in servers:
        if not isinstance(srv, dict) or srv.get('id') is None:
            continue
        sid = srv['id']
        if srv.get('status') == 'online':
            online_ids.append(sid)
            continue
        if sid in want or (include_autostart and srv.get('autostart')):
            try:
                async with http.post(
                    f'{FAY_MCP_HTTP}/api/mcp/servers/{sid}/connect',
                    timeout=aiohttp.ClientTimeout(total=timeout_s),
                ) as cr:
                    if cr.status == 200:
                        online_ids.append(sid)
            except Exception:
                pass
    return online_ids


async def ensure_fay_live(http, running: bool, timeout_s=25.0):
    """Ensure Fay core live loop (:5000 start-live/stop-live) matches target boolean."""
    current = await get_fay_run_status(http)
    if current is None:
        return False
    if bool(current) == bool(running):
        return True
    try:
        if running:
            async with http.post(f'{FAY_HTTP}/api/start-live', timeout=aiohttp.ClientTimeout(total=timeout_s)) as r:
                if r.status != 200:
                    return False
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if await get_fay_run_status(http):
                    return True
                await asyncio.sleep(0.25)
            return bool(await get_fay_run_status(http))
        else:
            prev_online = []
            try:
                async with http.get(f'{FAY_MCP_HTTP}/api/mcp/servers', timeout=aiohttp.ClientTimeout(total=3.0)) as mr:
                    if mr.status == 200:
                        prev_online = [s['id'] for s in json.loads(await mr.text()) if isinstance(s, dict) and s.get('status') == 'online']
            except Exception:
                pass
            try:
                async with http.post(f'{FAY_HTTP}/to-stop-talking', json={'username': FAY_USER}, timeout=aiohttp.ClientTimeout(total=3.0)) as r:
                    await r.read()
            except Exception:
                pass
            async with http.post(f'{FAY_HTTP}/api/stop-live', timeout=aiohttp.ClientTimeout(total=timeout_s)) as r:
                ok = r.status == 200
            if ok:
                await reconnect_mcp_servers(http, target_ids=prev_online, include_autostart=True)
            return ok
    except Exception:
        return False


async def interrupt_fay(http):
    for route, body in (('/to-stop-talking', {'username': FAY_USER}), ('/api/execution-cancel', {})):
        try:
            async with http.post(f'{FAY_HTTP}{route}', json=body, timeout=aiohttp.ClientTimeout(total=3.0)) as r:
                await r.read()
        except Exception:
            pass


class FayVoiceBuffer:
    """16kHz int16 mono server-side VAD for Mode B (Fay brain)."""

    def __init__(self, silence_ms=900, vad_threshold=0.65, listen_db_threshold=-40):
        self.configure(silence_ms, vad_threshold, listen_db_threshold)
        self.reset()

    def configure(self, silence_ms=900, vad_threshold=0.65, listen_db_threshold=-40):
        self.silence_limit = max(0.4, min(2.5, float(silence_ms) / 1000.0))
        base_onset = int(360 + max(0.0, float(vad_threshold) - 0.35) * 1050)
        db_onset = rms_from_db(listen_db_threshold)
        self.onset_rms = max(base_onset, db_onset)
        self.sustain_rms = int(self.onset_rms * 0.64)

    def reset(self):
        self.preroll = PcmTail(400)
        self.parts = []
        self.active = False
        self.onset_streak = 0
        self.seconds = 0.0
        self.silence = 0.0
        self.speech = 0.0

    def feed(self, pcm):
        if not pcm or len(pcm) % 2:
            return False, None
        duration = (len(pcm) // 2) / 16000.0
        rms = audioop.rms(pcm, 2)
        if not self.active:
            if rms >= self.onset_rms:
                self.onset_streak += len(pcm) // 2
            else:
                self.onset_streak = 0
                self.preroll.append(pcm)
                return False, None
            self.preroll.append(pcm)
            if self.onset_streak >= 4800:  # 300 ms at 16 kHz
                self.active = True
                self.parts = [self.preroll.take()]
                self.seconds = sum(len(p) for p in self.parts) / 32000.0
                self.speech = self.seconds
                self.silence = 0.0
                return True, None
            return False, None

        self.parts.append(pcm)
        self.seconds += duration
        if rms >= self.sustain_rms:
            self.silence = 0.0
            self.speech += duration
        else:
            self.silence += duration

        if self.seconds >= 12.0 or self.silence + 1e-6 >= self.silence_limit:
            result = b''.join(self.parts) if self.speech >= 0.25 else None
            self.reset()
            return False, result
        return False, None


def decode_audio_to_pcm16k(raw_bytes, filename=''):
    if not raw_bytes:
        return b''
    if raw_bytes[:4] == b'RIFF' and raw_bytes[8:12] == b'WAVE':
        with wave.open(io.BytesIO(raw_bytes), 'rb') as wf:
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            frames = wf.readframes(wf.getnframes())
        if sw != 2:
            frames = audioop.lin2lin(frames, sw, 2)
        if ch == 2:
            frames = audioop.tomono(frames, 2, 0.5, 0.5)
        elif ch > 2:
            import numpy as np
            arr = np.frombuffer(frames, dtype='<i2').reshape(-1, ch)
            frames = arr[:, 0].astype('<i2').tobytes()
        if sr != 16000:
            frames, _ = audioop.ratecv(frames, 2, 1, sr, 16000, None)
        return frames

    import av
    resampler = av.AudioResampler(format='s16', layout='mono', rate=16000)
    out = bytearray()
    with av.open(io.BytesIO(raw_bytes)) as container:
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                out.extend(resampled.to_ndarray().tobytes())
        for resampled in resampler.resample(None):
            out.extend(resampled.to_ndarray().tobytes())
    return bytes(out)


async def synthesize_fallback_pcm16k(text, voice=None):
    """Synthesize reply via DashScope Realtime TTS when Fay core WS 10002 emits no audio."""
    cfg = _read_bailian_tts_config()
    api_key = cfg.get('api_key')
    if not api_key or not str(text or '').strip():
        return b''
    chosen_voice = (voice or '').strip() or cfg['voice']
    out_chunks = bytearray()
    rate_state = None
    url = f"{cfg['realtime_url']}?model={cfg['realtime_model']}"
    hdr_kw = 'additional_headers' if 'additional_headers' in inspect.signature(websockets.connect).parameters else 'extra_headers'
    try:
        async with websockets.connect(
            url,
            **{hdr_kw: {'Authorization': 'Bearer ' + api_key}},
            open_timeout=10,
            close_timeout=2,
            max_size=4 * 1024 * 1024,
        ) as sock:
            async def send(kind, **data):
                await sock.send(json.dumps({'event_id': 'evt_' + uuid.uuid4().hex, 'type': kind, **data}, ensure_ascii=False))

            created = json.loads(await asyncio.wait_for(sock.recv(), timeout=12))
            if created.get('type') != 'session.created':
                return b''
            await send('session.update', session={
                'mode': 'commit',
                'voice': chosen_voice,
                'language_type': 'Chinese',
                'response_format': 'pcm',
                'sample_rate': 24000,
            })
            while True:
                ev = json.loads(await asyncio.wait_for(sock.recv(), timeout=12))
                if ev.get('type') == 'session.updated':
                    break
                if ev.get('type') == 'error':
                    return b''
            await send('input_text_buffer.append', text=str(text).strip()[:600])
            await send('input_text_buffer.commit')
            deadline = time.monotonic() + 45.0
            while time.monotonic() < deadline:
                ev = json.loads(await asyncio.wait_for(sock.recv(), timeout=20))
                kind = ev.get('type')
                if kind == 'response.audio.delta':
                    raw24 = base64.b64decode(ev.get('delta', ''), validate=True)
                    if raw24 and len(raw24) % 2 == 0:
                        converted, rate_state = audioop.ratecv(raw24, 2, 1, 24000, 16000, rate_state)
                        out_chunks.extend(converted)
                elif kind in ('response.done', 'error'):
                    break
            try:
                await send('session.finish')
            except Exception:
                pass
    except Exception:
        return b''
    return bytes(out_chunks)


class FayTurnRunner:
    """Connects to Fay WS 10002 output + SSE /v1/chat/completions for Mode B execution."""

    def __init__(self, http):
        self.http = http
        self.ws_task = None
        self.ws_connected = False
        self.active_turn_id = None
        self.inbox = None
        self.audio_metrics = Counter()
        self.running = False

    def start(self):
        if self.running:
            return
        self.running = True
        self.ws_task = asyncio.create_task(self._ws_loop())

    async def stop(self):
        self.running = False
        if self.ws_task:
            self.ws_task.cancel()
            await asyncio.gather(self.ws_task, return_exceptions=True)
            self.ws_task = None
        self.ws_connected = False

    async def _ws_loop(self):
        while self.running:
            try:
                async with self.http.ws_connect(FAY_WS_OUTPUT, heartbeat=15) as ws:
                    await ws.send_json({'Username': FAY_USER, 'Output': True})
                    self.ws_connected = True
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            continue
                        try:
                            payload = json.loads(msg.data)
                        except (ValueError, TypeError):
                            continue
                        if payload.get('Topic') != 'human' or payload.get('Username') != FAY_USER:
                            continue
                        data = payload.get('Data') or {}
                        if data.get('Key') != 'audio':
                            continue
                        if self.inbox and self.active_turn_id == self.inbox.turn_id:
                            self.inbox.accept(data)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.ws_connected = False
                await asyncio.sleep(2.0)
            self.ws_connected = False

    async def run_peizong_turn(self, session, turn, text):
        """Isolated cognitive Mode B flow for Peizong using Peizong Studio KB + Bellona TTS (never mutates Xiaolin Fay :5000)."""
        from human_turn_helpers import strip_control_tags
        response_id = 'pz_modeb_' + uuid.uuid4().hex
        session.response = response_id
        session.idle.clear()
        job = {
            'id': response_id,
            'generation': session.playback_generation if hasattr(type(session), 'playback_generation') else session.p.generation,
            'created_at': time.monotonic(),
            'pending': b'',
            'rate_state': None,
            'started': False,
            'audio_bytes': 0,
            'delta_count': 0,
            'enqueued_ms': 0.0,
            'last_progress_ms': -999.0,
            'text': '',
            'turn': turn,
            'calls': [],
        }
        turn_manager.remember_job(session.jobs, job)
        if len(session.jobs) > 128:
            for k in list(session.jobs)[:-64]:
                session.jobs.pop(k, None)
        session.playback_active = True
        await session.emit('response_started', response_id=response_id)

        def expired():
            return (turn.get('cancelled') or session.turn is not turn
                    or (turn.get('_revoked') and not session.gateway.router.current(turn)))

        try:
            # A read-only adapter can be injected by the private Peizong lab only.
            reader = getattr(session, 'peizong_reader', None)
            start = time.monotonic()
            if reader is not None:
                kb_res = await reader.lookup(session,turn,text)
                mem_res = dict(status='disabled',matches=[])
            else:
                kb_res = await session.gateway.router.search('knowledge', text, session.user, turn, avatar_id='peizong')
                if expired():
                    return
                mem_res = await session.gateway.router.search('memory', text, session.user, turn, avatar_id='peizong')
            searched = time.monotonic()
            if expired():
                return
            await session.emit('capability_result', turn_id=turn['id'], result=dict(coordinated=True, knowledge=kb_res, memory=mem_res))
            if expired():
                return
            cfg = _read_bailian_tts_config()
            api_key = cfg.get('api_key')
            if not api_key:
                raise RuntimeError('未配置百炼 API Key')
            context_blocks = []
            for m in kb_res.get('matches', []):
                context_blocks.append(f"[{m['title']}] {m['content']}")
            for m in mem_res.get('matches', []):
                context_blocks.append(f"[过往记忆] {m['content']}")
            sys_prompt = format_persona_prompt(session.gateway.peizong_persona)
            env_ctx = session.gateway.env_context()
            sys_prompt += f'\n{env_ctx}\n请使用自然亲切、口语化的中文回复（120字以内，无Markdown）。'
            if context_blocks:
                sys_prompt += '\n【范晓晴劳模创新示例馆知识库检索结果（请严格据此事实回答）】\n' + '\n'.join(context_blocks)
            if turn.get('_revoked') and any(r.get('message') for r in (kb_res,mem_res)):
                sys_prompt += '\n资料或记忆检索不完整，缺少证据时请说明无法核实。'

            url = 'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions'
            headers = {'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'}
            body = {
                'model': 'qwen-plus',
                'messages': [
                    {'role': 'system', 'content': sys_prompt},
                    {'role': 'user', 'content': text},
                ],
            }
            reply = reader.answer(text,kb_res) if reader is not None else ''
            if reader is not None:
                body['messages'][0]['content'] += '用简短中文直接回答所问。资料无法证实的细节请说明无法核实，不猜测。'
            if not reply:
                async with self.http.post(url, json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=25)) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f'Peizong Mode B HTTP {resp.status}')
                    payload = await resp.json()
                    reply = strip_control_tags((((payload.get('choices') or [{}])[0]).get('message') or {}).get('content') or '').strip()
            if not reply:
                reply = '您好，这个问题我暂时没有检索到足够明确的资料。'
            if expired():
                return
            job['text'] = reply
            await session.emit('assistant_text', response_id=response_id, text=reply)

            if reader is None:
                pcm = await synthesize_fallback_pcm16k(reply, voice='Bellona')
            else:
                generated = time.monotonic()
                pcm, hit = await reader.audio(reply, kb_res, synthesize_fallback_pcm16k)
                if expired():
                    return
                await session.emit('m31_timing',route=kb_res.get('route'),audio_cache=hit,
                    kb_ms=round((searched-start)*1000,2),llm_ms=round((generated-searched)*1000,2),
                    tts_ms=round((time.monotonic()-generated)*1000,2))
                if not pcm:
                    raise RuntimeError('Missing test speech')
            if expired():
                return
            if pcm and not turn.get('cancelled') and session.turn is turn:
                if session.gateway.settings.enabled('gestures'):
                    g = 'welcome-wave' if turn.get('wake_first') else infer_gesture_from_text(reply, avatar_id='peizong')
                    session.plan_gesture(g)
                await session.emit('subtitle_cue', response_id=response_id, start=0.0, duration=len(pcm) / 32000.0, text=reply)
                if expired():
                    return
                job['first_pcm_at'] = time.monotonic()
                job['audio_bytes'] = len(pcm)
                step = 3200
                for off in range(0, len(pcm), step):
                    if turn.get('cancelled') or session.turn is not turn:
                        break
                    chunk = pcm[off:off + step]
                    if off + step >= len(pcm):
                        job['pending'] = chunk
                        session.finish_audio(job)
                    else:
                        session.enqueue(job, chunk, end=False)
                        job['delta_count'] += 1
            elif not turn.get('cancelled') and session.turn is turn:
                turn['completed'] = True
                turn['answer'] = reply
                session.playback_active = False
                await session.emit('playback_done', response_id=response_id, total_ms=0)
            await session.emit('response_done', response_id=response_id, status='completed', audio_seconds=job['audio_bytes'] / 32000.0, input_to_pcm_ms=0)
            session.gateway.dlog.update_turn(
                turn['id'],
                assistant_text=reply,
                status='completed' if job['audio_bytes'] == 0 else None,
                detail=dict(audio_seconds=round(job['audio_bytes'] / 32000.0, 2)),
            )
        except asyncio.CancelledError:
            raise
        except Exception as err:
            if not turn.get('cancelled') and session.turn is turn:
                session.clear_local()
                await session.report_error('peizong_mode_b', '范总认知模式未完成：' + str(err)[:180], exc=err, turn_id=turn['id'])
        finally:
            if turn.get('_revoked') and session.turn is turn and expired():
                session.playback_active = False
                job['cancelled'] = True
            if self.active_turn_id == turn['id']:
                self.active_turn_id = None
            if session.turn is turn:
                session.idle.set()
                session.wake_activity = time.monotonic()

    async def run_turn(self, session, turn, text):
        """Execute one Mode B turn (routed to Fay :5000 for Xiaolin or isolated KB+Bellona for Peizong)."""
        if turn.get('avatar_id') == 'peizong':
            await self.run_peizong_turn(session, turn, text)
            return
        self.start()
        context = session.actions.context(turn['epoch'])
        if self.inbox:
            self.inbox.close()
        inbox = self.inbox = FayAudioInbox(turn['id'], context, self.audio_metrics)
        self.active_turn_id = turn['id']
        turn_id = turn['id']
        response_id = 'fay_' + uuid.uuid4().hex
        session.response = response_id
        session.idle.clear()
        job = {
            'id': response_id,
            'generation': session.playback_generation if hasattr(type(session), 'playback_generation') else session.p.generation,
            'created_at': time.monotonic(),
            'pending': b'',
            'rate_state': None,
            'started': False,
            'audio_bytes': 0,
            'delta_count': 0,
            'enqueued_ms': 0.0,
            'last_progress_ms': -999.0,
            'text': '',
            'turn': turn,
            'calls': [],
        }
        turn_manager.remember_job(session.jobs, job)
        if len(session.jobs) > 128:
            for k in list(session.jobs)[:-64]:
                session.jobs.pop(k, None)
        session.playback_active = True
        await session.emit('response_started', response_id=response_id)

        chat_done = asyncio.Event()
        reply_parts = []
        audio_started = False
        gesture_planned = False

        async def pump_pcm_bytes(pcm16k, action_obj=None, text_hint=''):
            nonlocal audio_started, gesture_planned
            if not pcm16k or turn.get('cancelled') or session.turn is not turn:
                return
            if 'first_pcm_at' not in job:
                job['first_pcm_at'] = time.monotonic()
            if not gesture_planned and session.gateway.settings.enabled('gestures'):
                g = map_fay_action(action_obj)
                if g == 'idle':
                    g = 'welcome-wave' if turn.get('wake_first') else infer_gesture_from_text(text_hint or ''.join(reply_parts))
                session.plan_gesture(g)
                gesture_planned = True
            audio_started = True
            if text_hint:
                await session.emit(
                    'subtitle_cue',
                    response_id=response_id,
                    start=job['audio_bytes'] / 32000.0,
                    duration=len(pcm16k) / 32000.0,
                    text=text_hint,
                )
            job['audio_bytes'] += len(pcm16k)
            job['pending'] += pcm16k
            count = max(0, (len(job['pending']) - 1) // 640) * 640
            if count:
                session.enqueue(job, job['pending'][:count], end=False)
                job['pending'] = job['pending'][count:]
                job['delta_count'] += 1
                await session.emit('audio_progress', response_id=response_id, seconds=job['audio_bytes'] / 32000.0)

        async def fetch_sse():
            try:
                live_ok = await ensure_fay_live(self.http, True)
                if not live_ok:
                    raise RuntimeError('Fay 核心服务当前未就绪，请检查 Fay 后台状态')
                req_body = {
                    'model': 'fay',
                    'user': FAY_USER,
                    'stream': True,
                    'messages': [{'role': 'user', 'content': text}],
                    'avatar_context': context,
                }
                async with self.http.post(
                    f'{FAY_HTTP}/v1/chat/completions',
                    json=req_body,
                    timeout=aiohttp.ClientTimeout(total=120),
                ) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f'Fay 问答返回 HTTP {resp.status}')
                    async for raw_line in resp.content:
                        if turn.get('cancelled') or session.turn is not turn:
                            return
                        line = raw_line.decode('utf-8', errors='replace').strip()
                        if not line.startswith('data:'):
                            continue
                        payload = line[5:].strip()
                        if payload == '[DONE]':
                            break
                        try:
                            chunk = json.loads(payload)
                        except ValueError:
                            continue
                        if isinstance(chunk, dict) and chunk.get('error'):
                            raise RuntimeError(str(chunk['error'])[:200])
                        for choice in chunk.get('choices', []):
                            delta = (choice.get('delta') or {}).get('content')
                            if delta:
                                reply_parts.append(delta)
                                job['text'] += delta
                                await session.emit('assistant_delta', response_id=response_id, text=delta)
                full_text = ''.join(reply_parts)
                if full_text.strip():
                    job['text'] = full_text
                    await session.emit('assistant_text', response_id=response_id, text=full_text)
            finally:
                chat_done.set()

        async def pump_fay_ws():
            idle_after_chat = 0.0
            while not turn.get('cancelled') and session.turn is turn:
                try:
                    item = await asyncio.wait_for(inbox.get(), timeout=0.35)
                except asyncio.TimeoutError:
                    if chat_done.is_set():
                        idle_after_chat += 0.35
                        if idle_after_chat >= (5.0 if audio_started else 4.0):
                            if inbox.pending or (audio_started and inbox.last is not None):
                                raise RuntimeError('Fay audio sequence gap')
                            self.audio_metrics['missing_end' if audio_started else 'fallback'] += 1
                            break
                    continue
                if item is None:
                    break
                idle_after_chat = 0.0
                audio_url = ''
                http_val = item.get('http_value') or ''
                val = item.get('value') or ''
                if http_val.startswith('http'):
                    audio_url = http_val
                elif '/audio/' in val:
                    idx = val.find('/audio/')
                    audio_url = FAY_HTTP + val[idx:]
                elif val.startswith('http'):
                    audio_url = val

                if not audio_url:
                    raise RuntimeError('Missing Fay audio location')
                try:
                    async with self.http.get(audio_url, timeout=aiohttp.ClientTimeout(total=15)) as ar:
                        if ar.status != 200:
                            raise RuntimeError('Fay audio HTTP failure')
                        raw_audio = await ar.read()
                    pcm16k = await asyncio.to_thread(decode_audio_to_pcm16k, raw_audio, audio_url)
                    if not pcm16k:
                        raise RuntimeError('Empty Fay audio')
                except Exception:
                    self.audio_metrics['download_or_decode_error'] += 1
                    if audio_started:
                        raise RuntimeError('Interrupted Fay audio stream') from None
                    break  # synthesize once from the completed SSE response
                await pump_pcm_bytes(pcm16k, action_obj=item.get('action'), text_hint=item.get('text', ''))

        sse_task = asyncio.create_task(fetch_sse())
        ws_task = asyncio.create_task(pump_fay_ws())
        try:
            await asyncio.gather(sse_task, ws_task)
            if turn.get('cancelled') or session.turn is not turn:
                return
            reply_text = (job['text'] or ''.join(reply_parts)).strip()
            if reply_text and job['audio_bytes'] == 0:
                fallback_pcm = await synthesize_fallback_pcm16k(reply_text)
                if fallback_pcm and not turn.get('cancelled') and session.turn is turn:
                    await pump_pcm_bytes(fallback_pcm, text_hint=reply_text)
            if job['audio_bytes'] > 0 and not turn.get('cancelled') and session.turn is turn:
                session.finish_audio(job)
            elif not turn.get('cancelled') and session.turn is turn:
                turn['completed'] = True
                turn['answer'] = reply_text
                session.playback_active = False
                await session.emit('playback_done', response_id=response_id, total_ms=0)
            await session.emit(
                'response_done',
                response_id=response_id,
                status='completed',
                audio_seconds=job['audio_bytes'] / 32000.0,
                input_to_pcm_ms=0,
            )
            if reply_text:
                session.gateway.dlog.update_turn(
                    turn_id,
                    assistant_text=reply_text,
                    status='completed' if job['audio_bytes'] == 0 else None,
                    detail=dict(audio_seconds=round(job['audio_bytes'] / 32000.0, 2), fay_audio_bytes=job['audio_bytes']),
                )
        except asyncio.CancelledError:
            sse_task.cancel()
            ws_task.cancel()
            raise
        except Exception as err:
            sse_task.cancel()
            ws_task.cancel()
            if not turn.get('cancelled') and session.turn is turn:
                session.clear_local()
                await session.report_error('fay_agent', 'Fay 认知模式调用失败：' + str(err)[:180], exc=err, turn_id=turn_id)
        finally:
            inbox.close()
            for task in (sse_task,ws_task):
                task.cancel()
            await asyncio.gather(sse_task,ws_task,return_exceptions=True)
            if self.inbox is inbox:
                self.inbox = None
                self.active_turn_id = None
            if session.turn is turn:
                session.idle.set()
                session.wake_activity = time.monotonic()
