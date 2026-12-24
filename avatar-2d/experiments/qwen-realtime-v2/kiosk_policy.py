"""Single-avatar kiosk. The display is never an administrator."""
import asyncio
import hmac
import json
import os
import re
from pathlib import Path
from aiohttp import web

ENABLED=os.getenv('XIAOLIN_KIOSK')=='1'
PEIZONG=os.getenv('PEIZONG_PREVIEW')=='1'
if PEIZONG and (not ENABLED or os.getenv('XIAOLIN_ONLY')=='1'):
    raise RuntimeError('Peizong preview requires dedicated kiosk mode')
ADMIN=Path('/run/secrets/xiaolin-admin.key')
IPC=Path('/run/xiaolin-m31/knowledge.sock')
DRAIN=Path('/formal/.draining')
PUBLIC={'/','/demo.js','/ws','/admin','/api/weather','/api/avatars','/api/poster',
        '/api/rtc-config','/api/offer','/api/health'}
EDITABLE={'model','wake_word','idle_timeout_seconds','listen_db_threshold',
          'barge_in_db_threshold','barge_in_enabled','mic_agc_enabled','gestures_enabled','knowledge_enabled'}
MODELS={'qwen-audio-3.1-realtime-flash','doubao-seeduplex-3.0'}
PEIZONG_PLUS='qwen-audio-3.1-realtime-plus'


def model_allowed(model):
    return isinstance(model,str) and (model in MODELS or (PEIZONG and model==PEIZONG_PLUS))


def manager(request):
    token=request.headers.get('X-Xiaolin-Admin','')
    if not re.fullmatch('[a-f0-9]{64}',token):
        return False
    try:
        return hmac.compare_digest(ADMIN.read_bytes().strip(),token.encode())
    except OSError:
        return False


@web.middleware
async def gate(request,handler):
    if not ENABLED:
        return await handler(request)
    if DRAIN.exists() and request.path!='/api/health':
        raise web.HTTPServiceUnavailable(text='正在交接展示，请稍后重试')
    if request.path not in PUBLIC and not manager(request):
        raise web.HTTPForbidden(text='需要管理员身份')
    if request.path.startswith('/api/fay') or request.path=='/api/avatar':
        raise web.HTTPForbidden()
    response=await handler(request)
    if not response.prepared:
        response.headers['Cache-Control']='no-store'
        response.headers['Referrer-Policy']='no-referrer'
        response.headers['X-Frame-Options']='DENY'
    return response


def validate_settings(data):
    if PEIZONG:
        if not isinstance(data,dict) or not data or set(data)-{'model','search_mode'}:
            raise web.HTTPForbidden(text='范总展厅仅允许设置模型和联网模式')
        if ('model' in data and not model_allowed(data['model'])) or (
                'search_mode' in data and data['search_mode'] not in ('smart','force','off')):
            raise web.HTTPBadRequest(text='不支持的模型或联网模式')
        return
    if (not isinstance(data,dict) or not data or set(data)-EDITABLE
            or ('model' in data and not model_allowed(data['model']))):
        raise web.HTTPBadRequest(text='此配置未开放')


def check_profile(cfg):
    if (not model_allowed(cfg['model']) or cfg['avatar_id']!=('peizong' if PEIZONG else 'xiaolin') or cfg['dialogue_mode']!='qwen_realtime'
            or (PEIZONG and (not cfg['knowledge_enabled'] or not cfg['coordinator_enabled']))
            or cfg['memory_enabled'] or cfg['mcp_enabled'] or cfg['lipsync_backend']!='wav2lip'):
        raise RuntimeError('Unsafe kiosk configuration')


class M31:
    def __init__(self,path=IPC):
        self.path=path
        self.generation=0

    async def request(self,op,**kwargs):
        async def run():
            rx,tx=await asyncio.open_unix_connection(str(self.path),limit=256*1024)
            try:
                tx.write(json.dumps(dict(avatar='xiaolin',op=op,**kwargs),ensure_ascii=False).encode()+b'\n')
                await tx.drain()
                data=json.loads(await rx.readline())
                if data.get('status') not in ('ok','empty','no_match','not_requested','missing'):
                    raise ValueError('M31 unavailable')
                return data
            finally:
                tx.close()
        try:
            result=await asyncio.wait_for(run(),2 if op=='search' else 14)
            if op in ('add','remove'):
                self.generation+=1
            return result
        except (OSError,ValueError,TimeoutError,AttributeError):
            raise web.HTTPServiceUnavailable(text='小霖独立知识库暂不可用') from None

    @staticmethod
    def discard(turn):
        ready=turn.pop('_m31_transcript',None)
        if ready is not None:
            ready.set()
        pending=turn.pop('_m31_pending',None)
        if pending:
            pending[-1].cancel()

    @staticmethod
    def query_key(query):
        # Preserve numbers, qualifiers and negation. Different tool queries
        # must still use their own retrieval, even for the same project.
        return re.sub(r'^(?:我想问一下|请问)[，, ]*','',query.strip().rstrip('。？?！!')).strip()

    def prefetch(self,router,turn,transcript):
        if (turn.get('avatar_id')!='xiaolin' or turn.get('source')!='voice'
                or turn.get('welcome_only') or turn.get('completed') or 'coordination_task' in turn
                or not turn.get('lookups',{}).get('knowledge') or '_m31_pending' in turn
                or not 2<=len(transcript)<=500 or not router.allowed(turn,'knowledge')
                or not re.search(r'项目|业务|产品|案例|展厅|工单|热线|微电网|园区|工惠|访客|丰迈德|徐州移动',transcript)):
            return
        async def read():
            try:
                return await self.request('search',query=transcript)
            except web.HTTPServiceUnavailable:
                return None
        turn['_m31_pending']=(self.query_key(transcript),self.generation,asyncio.create_task(read()))
        if turn.get('trace'):turn['trace'].mark('prefetch')

    async def search(self,router,turn,query):
        if turn.get('avatar_id')!='xiaolin' or not router.allowed(turn,'knowledge'):
            self.discard(turn)
            return dict(status='disabled',matches=[])
        if query.strip()=='原句':
            # Tool arguments occasionally arrive before the transcript.
            # Never borrow text from another turn or query the literal marker.
            if turn.get('source')=='voice' and not turn.get('text') and not turn.get('asr_received'):
                ready=turn.setdefault('_m31_transcript',asyncio.Event())
                try:
                    await asyncio.wait_for(ready.wait(),.35)
                except asyncio.TimeoutError:
                    pass
                finally:
                    turn.pop('_m31_transcript',None)
                if not router.allowed(turn,'knowledge') or turn.get('completed'):
                    self.discard(turn)
                    return dict(status='stale',matches=[])
            query=(turn.get('text') or '').strip()
            if not 1<=len(query)<=500:
                self.discard(turn)
                return dict(status='unavailable',matches=[],message='本轮原话尚未就绪，请用户复述')
        pending=turn.pop('_m31_pending',None)
        if pending:
            key,generation,task=pending
            hit=False
            if (key==self.query_key(query) and generation==self.generation
                    and task.done() and not task.cancelled()):
                cached=task.result()
                hit=bool(cached and cached.get('status')=='ok' and cached.get('matches'))
            else:
                task.cancel()
            if turn.get('trace'):turn['trace'].data['prefetch_hit']=hit
            if hit:return cached
        try:
            result=await self.request('search',query=query)
        except web.HTTPServiceUnavailable:
            return dict(status='unavailable',matches=[],message='资料暂时无法核实，禁止推测')
        if not router.allowed(turn,'knowledge'):
            return dict(status='stale',matches=[])
        return result
