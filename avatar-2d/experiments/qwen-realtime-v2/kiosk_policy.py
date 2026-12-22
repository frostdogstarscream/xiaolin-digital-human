"""Single-avatar kiosk. The display is never an administrator."""
import asyncio
import hmac
import json
import os
import re
from pathlib import Path
from aiohttp import web

ENABLED=os.getenv('XIAOLIN_KIOSK')=='1'
ADMIN=Path('/run/secrets/xiaolin-admin.key')
IPC=Path('/run/xiaolin-m31/knowledge.sock')
DRAIN=Path('/formal/.draining')
PUBLIC={'/','/demo.js','/ws','/admin','/api/weather','/api/avatars','/api/poster',
        '/api/rtc-config','/api/offer','/api/health'}
EDITABLE={'model','wake_word','idle_timeout_seconds','listen_db_threshold',
          'barge_in_db_threshold','barge_in_enabled','mic_agc_enabled','gestures_enabled','knowledge_enabled'}
MODELS={'qwen-audio-3.1-realtime-flash','doubao-seeduplex-3.0'}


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
    if (not isinstance(data,dict) or not data or set(data)-EDITABLE
            or ('model' in data and (not isinstance(data['model'],str) or data['model'] not in MODELS))):
        raise web.HTTPBadRequest(text='此配置未开放')


def check_profile(cfg):
    if (cfg['model'] not in MODELS or cfg['avatar_id']!='xiaolin' or cfg['dialogue_mode']!='qwen_realtime'
            or cfg['memory_enabled'] or cfg['mcp_enabled'] or cfg['lipsync_backend']!='wav2lip'):
        raise RuntimeError('Unsafe kiosk configuration')


class M31:
    def __init__(self,path=IPC):
        self.path=path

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
            return await asyncio.wait_for(run(),2 if op=='search' else 14)
        except (OSError,ValueError,TimeoutError,AttributeError):
            raise web.HTTPServiceUnavailable(text='小霖独立知识库暂不可用') from None

    async def search(self,router,turn,query):
        if turn.get('avatar_id')!='xiaolin' or not router.allowed(turn,'knowledge'):
            return dict(status='disabled',matches=[])
        try:
            result=await self.request('search',query=query)
        except web.HTTPServiceUnavailable:
            return dict(status='unavailable',matches=[],message='资料暂时无法核实，禁止推测')
        if not router.allowed(turn,'knowledge'):
            return dict(status='stale',matches=[])
        return result
