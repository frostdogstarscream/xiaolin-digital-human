"""Workspace-pinned Qwen realtime transport with per-avatar voice routing."""
import asyncio, configparser, inspect, json, os, uuid
from collections import deque
from pathlib import Path
import websockets

ROOT=Path(__file__).resolve().parents[2]
MODEL='qwen-audio-3.1-realtime-flash'
URL='wss://ws-sli5zyn7ll8uy18r.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model='+MODEL
VOICE='longanqian_v3.1'

AVATAR_VOICES={
    'xiaolin':{
        'qwen-audio-3.1-realtime-flash':'longanqian_v3.1',
        'qwen-audio-3.1-realtime-plus':'longanqian_v3.1',
        'default':'longanqian_v3.1',
    },
    'peizong':{
        'qwen-audio-3.1-realtime-flash':'qwen-audio-3.1-realtime-flash-samplevoice-00000000000000000000000000000002',
        'qwen-audio-3.1-realtime-plus':'qwen-audio-3.1-realtime-plus-samplevoice-00000000000000000000000000000001',
        'default':'qwen-audio-3.1-realtime-flash-samplevoice-00000000000000000000000000000002',
    },
}

def voice_for(avatar_id='xiaolin',model=MODEL):
    mapping=AVATAR_VOICES.get(avatar_id,AVATAR_VOICES['xiaolin'])
    return mapping.get(model,mapping['default'])

def api_key():
    path=Path(os.environ.get('FAY_SYSTEM_CONF',str(ROOT.parent/'fay-ue4/runtime/fay-local/app/system.conf')))
    config=configparser.ConfigParser(interpolation=None);config.read(path,encoding='utf-8-sig')
    key=config.get('key','bailian_tts_api_key',fallback='').strip()
    if not key:raise RuntimeError('Existing Bailian TTS credential is not configured')
    return key

class ProviderError(RuntimeError): pass

class QwenConnection:
    BENIGN_CLEANUP_TYPES=('response.cancel','input_audio_buffer.clear','conversation.item.truncate')
    def __init__(self,model=MODEL,instructions='',tools=None,coordinated=False,vad_threshold=0.65,vad_silence_ms=900,speech_rate=None,voice=None):
        self.ws=None;self.key=None;self.model=model;self.voice=voice or VOICE;self.instructions=instructions;self.tools=tools or [];self.coordinated=coordinated
        self.vad_threshold=float(vad_threshold);self.vad_silence_ms=int(vad_silence_ms)
        self.speech_rate=float(speech_rate) if speech_rate is not None else None
        self._benign_event_ids=deque(maxlen=32)
    def turn_detection_spec(self):
        return dict(type='server_vad',threshold=self.vad_threshold,silence_duration_ms=self.vad_silence_ms)
    async def update_vad(self,vad_threshold,vad_silence_ms):
        self.vad_threshold=float(vad_threshold);self.vad_silence_ms=int(vad_silence_ms)
        if self.ws:await self.send('session.update',session=dict(turn_detection=self.turn_detection_spec()))
    async def send(self,kind,**data):
        event_id='evt_'+uuid.uuid4().hex
        if kind in self.BENIGN_CLEANUP_TYPES:
            self._benign_event_ids.append(event_id)
        await self.ws.send(json.dumps(dict(type=kind,event_id=event_id,**data),ensure_ascii=False))
    async def receive(self):
        event=json.loads(await self.ws.recv())
        if event.get('type')=='error':
            raw_err=event.get('error',{}) if isinstance(event.get('error'),dict) else {}
            key_val=self.key or '<unset>'
            sanitized={k:(str(v).replace(key_val,'[redacted]') if isinstance(v,str) else v) for k,v in raw_err.items()}
            code=str(sanitized.get('code') or sanitized.get('type') or 'unknown')
            err_type=str(sanitized.get('type') or '')
            param=str(sanitized.get('param') or '')
            msg_low=str(sanitized.get('message') or '').lower()
            ref_ids={x for x in (event.get('event_id'),sanitized.get('event_id')) if isinstance(x,str)}
            if (
                code in ('response_cancel_not_active','input_audio_buffer_clear_empty','item_truncate_invalid')
                or 'no active response' in msg_low
                or (param in self.BENIGN_CLEANUP_TYPES and (code=='invalid_value' or err_type=='invalid_request_error'))
                or (bool(ref_ids & set(self._benign_event_ids)) and (code=='invalid_value' or err_type=='invalid_request_error'))
            ):
                return {'type':'provider_warning','error':sanitized}
            message=str(sanitized.get('message','Provider request failed'))
            err=ProviderError(code+': '+message[:300])
            err.raw_error=sanitized
            raise err
        return event
    async def connect(self):
        self.key=api_key()
        name='additional_headers' if 'additional_headers' in inspect.signature(websockets.connect).parameters else 'extra_headers'
        kwargs={name:{'Authorization':'Bearer '+self.key},'open_timeout':15,'close_timeout':3,'max_size':8*1024*1024}
        try:
            self.ws=await websockets.connect(URL.rsplit('=',1)[0]+'='+self.model,**kwargs)
            created=await asyncio.wait_for(self.receive(),20)
            if created.get('type')!='session.created':raise ProviderError('Missing session.created')
            session_cfg=dict(modalities=['text','audio'],voice=self.voice,
                instructions=self.instructions,tools=self.tools,
                input_audio_format='pcm',output_audio_format='pcm',
                turn_detection=self.turn_detection_spec())
            if self.speech_rate is not None:
                session_cfg['speech_rate']=self.speech_rate
            await self.send('session.update',session=session_cfg)
            while True:
                event=await asyncio.wait_for(self.receive(),20)
                if event.get('type')=='session.updated':return event['session']
        except Exception:
            await self.close();raise
    async def close(self):
        if self.ws:await self.ws.close();self.ws=None
        self.key=None
