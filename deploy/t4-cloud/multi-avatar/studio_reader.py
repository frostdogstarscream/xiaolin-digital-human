"""Read-only M3.1 fixture adapter. Install ONLY inside the loopback Peizong evaluation copy."""
import asyncio
import json
import os
from pathlib import Path



class StudioReader:
    @staticmethod
    async def audio(*args):
        from m31_runtime import audio
        return await audio(*args)

    @staticmethod
    def check(session,turn):
        cfg=session.gateway.settings.value
        if (os.getenv('MULTI_AVATAR_RELEASE_ID')!='m31-peizong'
                or os.getenv('QWEN_DEMO_PORT')!='18771'
                or Path('/formal/activated.json').exists()
                or not session.user.endswith(':m31') or session.closed
                or session.current_avatar_id()!='peizong' or turn.get('avatar_id')!='peizong'
                or session.turn is not turn or turn.get('cancelled')
                or cfg['revision']!=turn['revision'] or cfg['dialogue_mode']!='fay_agent'
                or not cfg['knowledge_enabled'] or cfg['memory_enabled'] or cfg['mcp_enabled']):
            raise PermissionError('M3.1 evaluation scope unavailable')

    async def lookup(self,session,turn,text):
        self.check(session,turn)
        async def query():
            rx,tx=await asyncio.open_unix_connection('/ipc/reader.sock')
            try:
                tx.write(json.dumps(text,ensure_ascii=False).encode()+b'\n')
                await tx.drain()
                return json.loads(await rx.readline())
            finally:
                tx.close()
                await tx.wait_closed()
        result=await asyncio.wait_for(query(),1.2)
        self.check(session,turn)
        if result['status'] not in ('ok','not_requested') or len(result['matches'])>3:
            raise RuntimeError('M3.1 reader unavailable')
        return result

    @staticmethod
    def answer(text,result):
        from guard import missing_contact
        matches=result['matches']
        if missing_contact(text,matches):
            return '现有资料无法核实示例馆的联系电话。'
        if result.get('route')=='faq' and matches:
            return matches[0]['content']
        return ''


def install(root):
    if root.is_symlink() or not root.resolve().is_relative_to(Path('/opt/xiaolin/evaluations')):
        raise RuntimeError('Not an isolated lab')
    path=root/'avatar-2d/experiments/qwen-realtime-v2/gateway50.py'
    if path.resolve()!=path or path.stat().st_nlink!=1 or (root/'activated.json').exists():
        raise RuntimeError('Not a disposable copy')
    s=path.read_text(encoding='utf8')
    presenter = 'self.p,self.release_render=renderer.presenter(opt,callback,aid)'
    if 'self.media=LiveMedia.open(' in s:
        presenter = 'self.media=LiveMedia.open('
    elif presenter not in s:
        presenter = 'self.p=self.gateway.engine.Presenter(opt,self.gateway.assets,callback)'
    instrumented = "opt.check_alignment=True;" + presenter
    if 'self._attach_legacy_media(aid,AVATARS)' in s:
        # The lab only checks the original alignment instrumentation.
        presenter = "                if routes is None:\n                    self._attach_legacy_media(aid,AVATARS)"
        instrumented = ("                if routes is not None:raise RuntimeError('Unsupported lab renderer')\n"
                        "                if routes is None:\n                    self._attach_legacy_media(aid,AVATARS,check_alignment=True)")
    for old,new in (
        ("    origin=request.headers.get('Origin')",
         """    if request.path not in ('/api/health','/api/rtc-config','/api/offer','/ws','/','/demo.js'):raise web.HTTPForbidden()
    origin=request.headers.get('Origin')"""),
        ("        scope=request.query.get('scope','default')",
         """        if request.remote!='127.0.0.1' or request.query.get('scope')!='m31':raise web.HTTPForbidden()
        scope='m31'"""),
        (presenter, instrumented),
        ("        self._warm_task=asyncio.create_task(self._warm_welcome_cache())",
         "        self._warm_task=None;self._weather_task=None\n        return"),
        ("    async def refresh_fay_state(self,max_age=0):",
         "    async def refresh_fay_state(self,max_age=0):\n        return self.fay_summary()"),
        ("skip_local_memory=self.validation or (self.is_fay_mode() and aid=='xiaolin')","skip_local_memory=True"),
        ("                        if kind=='media_metrics':",
         """                        if kind=='m31':
                            from studio_reader import StudioReader
                            if data.get('arm')!='m3' or session.playback_active:raise RuntimeError('Invalid lab state')
                            session.peizong_reader=StudioReader()
                            await session.start()
                            session.awake=True
                            session.wake_listening=False
                            await session.emit('armed',arm='m3')
                        elif kind=='media_metrics':"""),
    ):
        if s.count(old)!=1:raise ValueError('Unexpected gateway revision')
        s=s.replace(old,new)
    compile(s,str(path),'exec')
    path.write_text(s,encoding='utf8')

def install_stream(root):
    """Add the M3.1 streaming experiment to a disposable gateway copy only."""
    if root.is_symlink() or not root.resolve().is_relative_to(Path('/opt/xiaolin/evaluations')):
        raise RuntimeError('Not an isolated lab')
    folder=root/'avatar-2d/experiments/qwen-realtime-v2'
    def rewrite(name,edits):
        path=folder/name
        if path.resolve()!=path or path.stat().st_nlink!=1 or (root/'activated.json').exists():
            raise RuntimeError('Not a disposable copy')
        s=path.read_text(encoding='utf8')
        for old,new in edits:
            if s.count(old)!=1:raise ValueError('Unexpected streaming revision '+name+' '+old[:20])
            s=s.replace(old,new)
        compile(s,str(path),'exec')
        path.write_text(s,encoding='utf8')

    rewrite('m31_runtime.py',[
        ('audio(reply,result,synthesize):','audio(reply,result,synthesize,on_chunk=None):'),
        ('await synthesize(reply,voice="Bellona")','await synthesize(reply,voice="Bellona",on_chunk=on_chunk)')])
    rewrite('fay_bridge.py',[
        ('async def synthesize_fallback_pcm16k(text, voice=None):',
         'async def synthesize_fallback_pcm16k(text, voice=None, on_chunk=None):'),
        ('            close_timeout=2,','            close_timeout=.12 if on_chunk else 2,'),
        ('                        out_chunks.extend(converted)',
         '                        out_chunks.extend(converted)\n                        if on_chunk:on_chunk(converted)'),
        ("""                elif kind in ('response.done', 'error'):
                    break
            try:""","""                elif kind in ('response.done', 'error'):
                    if on_chunk and (kind=='error' or (ev.get('response') or {}).get('status','completed')!='completed'):
                        return b''
                    break
            else:
                if on_chunk:return b''
            try:"""),
        ('            if reader is None:\n                pcm = await synthesize_fallback_pcm16k(reply, voice=',
         '            stream = None\n            if reader is None:\n                pcm = await synthesize_fallback_pcm16k(reply, voice='),
        ('                pcm, hit = await reader.audio(reply, kb_res, synthesize_fallback_pcm16k)',
         """                from stream import Stream
                def prepare():
                    reader.check(session,turn)
                    if session.gateway.settings.enabled('gestures'):
                        session.plan_gesture('welcome-wave' if turn.get('wake_first') else infer_gesture_from_text(reply,avatar_id='peizong'))
                stream=Stream(session,turn,job,prepare)
                await session.emit('m31_lookup',route=kb_res.get('route'),kb_ms=round((searched-start)*1000,2),
                    llm_ms=round((generated-searched)*1000,2))
                pcm, hit = await reader.audio(reply,kb_res,synthesize_fallback_pcm16k,stream)"""),
        ("await session.emit('m31_timing',route=kb_res.get('route'),audio_cache=hit,",
         """await session.emit('m31_timing',route=kb_res.get('route'),audio_cache=hit,
                    first_enqueue_ms=round((stream.first-generated)*1000,2) if stream.first else None,"""),
        ("            if pcm and not turn.get('cancelled') and session.turn is turn:\n                if session.gateway.settings.enabled('gestures'):",
         """            if stream and stream.first:
                reader.check(session,turn)
                stream.finish(pcm)
                await session.emit('subtitle_cue',response_id=response_id,start=0.0,duration=len(pcm)/32000.0,text=reply)
            elif pcm and not turn.get('cancelled') and session.turn is turn:
                if session.gateway.settings.enabled('gestures'):""")])

