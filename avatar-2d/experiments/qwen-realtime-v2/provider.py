"""Workspace-pinned Qwen realtime transport with per-avatar voice routing."""
import asyncio, configparser, json, os, uuid
from collections import deque
from pathlib import Path
import time
from websockets.legacy.client import WebSocketClientProtocol, connect as ws_connect

from role_profiles import MODEL, SEED_MODEL, voice_for

# Legacy adapter defaults. Session routing always supplies an explicit voice.
SEED_VOICE = voice_for('xiaolin', SEED_MODEL)
PEIZONG_SEED_VOICE = voice_for('peizong', SEED_MODEL)


class TimedText(str):
    pass


class ArrivalProtocol(WebSocketClientProtocol):
    """Stamp complete text messages before websockets puts them on its queue."""
    async def read_message(self):
        raw=await super().read_message()
        if not isinstance(raw,str):return raw
        at=time.monotonic()
        result=TimedText(raw)
        result.frame_at=at
        return result


async def read_event(ws):
    raw=await ws.recv()
    event=json.loads(raw)
    event.pop('_frame_at',None)
    event.pop('_signal',None)
    if hasattr(raw,'frame_at'):event['_frame_at']=raw.frame_at
    return event


ROOT=Path(__file__).resolve().parents[2]
URL='wss://ws-sli5zyn7ll8uy18r.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model='+MODEL
VOICE=voice_for('xiaolin', MODEL)

def api_key():
    path=Path(os.environ.get('FAY_SYSTEM_CONF',str(ROOT.parent/'fay-ue4/runtime/fay-local/app/system.conf')))
    config=configparser.ConfigParser(interpolation=None);config.read(path,encoding='utf-8-sig')
    key=config.get('key','bailian_tts_api_key',fallback='').strip()
    if not key:raise RuntimeError('Existing Bailian TTS credential is not configured')
    return key

class ProviderError(RuntimeError): pass


class ProviderAccountError(ProviderError):
    """A terminal account failure, independent of transport and tool schemas."""

    error_code = 'Arrearage'

    def __init__(self):
        # Do not store the account, provider message, request ID or credentials.
        super().__init__('实时对话服务暂不可用，请联系管理员检查模型账户。')
        self.raw_error = {'code': self.error_code}


class QwenConnection:
    BENIGN_CLEANUP_TYPES=('response.cancel','input_audio_buffer.clear','conversation.item.truncate')
    def __init__(self,model=MODEL,instructions='',tools=None,coordinated=False,vad_threshold=0.65,vad_silence_ms=900,speech_rate=None,voice=None,turn_mode='server_vad'):
        if turn_mode not in ('server_vad','smart_turn','smart_turn_v2'):
            raise ValueError('Unknown Qwen turn detection mode')
        self.turn_mode=turn_mode
        self._audio_started=False;self.ws=None;self.key=None;self.model=model;self.voice=voice or VOICE;self.instructions=instructions;self.tools=tools or [];self.coordinated=coordinated
        self.vad_threshold=float(vad_threshold);self.vad_silence_ms=int(vad_silence_ms)
        self.speech_rate=float(speech_rate) if speech_rate is not None else None
        self._benign_event_ids=deque(maxlen=32)
    def turn_detection_spec(self):
        if self.turn_mode!='server_vad':
            return dict(type=self.turn_mode,threshold=self.vad_threshold)
        return dict(type='server_vad',threshold=self.vad_threshold,silence_duration_ms=self.vad_silence_ms)
    async def update_vad(self,vad_threshold,vad_silence_ms):
        if (float(vad_threshold),int(vad_silence_ms))==(self.vad_threshold,self.vad_silence_ms):return True
        # Qwen rejects turn_detection changes after the first audio append.
        if self._audio_started:return False
        self.vad_threshold=float(vad_threshold);self.vad_silence_ms=int(vad_silence_ms)
        if self.ws:await self.send('session.update',session=dict(turn_detection=self.turn_detection_spec()))
        return True
    async def send(self,kind,**data):
        if kind=='input_audio_buffer.append':self._audio_started=True
        event_id='evt_'+uuid.uuid4().hex
        if kind in self.BENIGN_CLEANUP_TYPES:
            self._benign_event_ids.append(event_id)
        await self.ws.send(json.dumps(dict(type=kind,event_id=event_id,**data),ensure_ascii=False))
    async def receive(self):
        event=await read_event(self.ws)
        kind=event.get('type')
        if kind=='input_audio_buffer.speech_started':
            self.speech_count=getattr(self,'speech_count',0)+1
        # A successful session.created may be followed by a flat rejection
        # with no event type. Do not wait for the subsequent socket close.
        if kind is None or kind=='error':
            nested=event.get('error')
            if (str(event.get('code','')).casefold()=='arrearage'
                    or (isinstance(nested,dict) and str(nested.get('code','')).casefold()=='arrearage')):
                raise ProviderAccountError()
        if kind=='error':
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
    async def open_link(self):
        """Authenticate only. No session configuration or user content during local wake ASR."""
        self.key=api_key()
        name='extra_headers'
        kwargs={name:{'Authorization':'Bearer '+self.key},'open_timeout':15,'close_timeout':3,'max_size':8*1024*1024}
        try:
            if self.model==SEED_MODEL:raise ProviderError('Wrong provider route')
            self.ws=await ws_connect(URL.rsplit('=',1)[0]+'='+self.model,create_protocol=ArrivalProtocol,**kwargs)
            self.request_id=self.ws.response_headers.get('x-request-id')
            created=await asyncio.wait_for(self.receive(),20)
            if created.get('type')!='session.created':raise ProviderError('Missing session.created')
            self.opened_at=time.monotonic()
            self.speech_count=0
        except ProviderAccountError:
            await self._close_rejected()
            raise
        except (Exception, asyncio.CancelledError):
            await self.close();raise

    def take_link(self, other):
        if (other.model!=self.model or self.ws or not other.ws or other.ws.closed
                or other._audio_started or time.monotonic()-other.opened_at>3):
            return False
        self.ws,other.ws=other.ws,None
        self.key,other.key=other.key,None
        self.opened_at,self.request_id=other.opened_at,other.request_id
        self.speech_count=0
        return True

    async def connect(self):
        self.preconnected=self.ws is not None
        # open_link owns cleanup until it has returned a created session.
        if not self.preconnected:await self.open_link()
        try:
            session_cfg=dict(modalities=['text','audio'],voice=self.voice,
                instructions=self.instructions,tools=self.tools,
                input_audio_format='pcm',output_audio_format='pcm',
                turn_detection=self.turn_detection_spec())
            if getattr(self,'test_disable_thinking',False) and self.model==MODEL:
                session_cfg['enable_thinking']=False
            if self.speech_rate is not None:
                session_cfg['speech_rate']=self.speech_rate
            await self.send('session.update',session=session_cfg)
            while True:
                event=await asyncio.wait_for(self.receive(),20)
                if event.get('type')=='session.updated':
                    if self.turn_mode!='server_vad':
                        actual=event['session'].get('turn_detection') or {}
                        if actual.get('type')!=self.turn_mode:
                            raise ProviderError('Unconfirmed Qwen turn mode')
                    if getattr(self,'test_disable_thinking',False) and event['session'].get('enable_thinking') is not False:
                        raise ProviderError('Unconfirmed validation mode')
                    return event['session']
        except ProviderAccountError:
            await self._close_rejected()
            raise
        except (Exception, asyncio.CancelledError):
            await self.close();raise

    async def _close_rejected(self):
        # The peer may stop replying after denying admission. A broken close
        # must not turn a terminal refusal into a retry on a borrowed socket.
        ws, self.ws = self.ws, None
        if ws is None:
            return
        try:
            await asyncio.wait_for(ws.close(), timeout=0.5)
        except (Exception, asyncio.CancelledError) as failure:
            transport = getattr(ws, 'transport', None)
            if transport is not None:
                try:
                    transport.abort()
                except Exception:
                    pass
            if isinstance(failure, asyncio.CancelledError):
                raise

    async def close(self):
        if self.ws:await self.ws.close();self.ws=None
        self.key=None
