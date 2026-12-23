"""Build candidate-only instrumentation. Refuse to edit any source outside the fresh lab."""
from pathlib import Path
import os
import textwrap

def patch(lab):
    if not lab.resolve().name.startswith("knowledge-m31-") or lab.is_symlink():
        raise ValueError("Expected an independent lab")
    folder=lab/"formal/avatar-2d/experiments/qwen-realtime-v2"
    def edit(name, pairs):
        path=folder/name
        assert path.resolve().is_relative_to(lab.resolve()) and path.stat().st_nlink==1
        s=path.read_text()
        for before,after in pairs:
            assert s.count(before)==1,before
            s=s.replace(before,after)
        compile(s,name,"exec")
        path.write_text(s)
    edit("gateway50.py",[
        ("if self.validation:\n                opt.check_alignment=True",
         "opt.check_alignment=True\n            if self.validation:\n                opt.check_alignment=True"),
        ("skip_local_memory=self.validation or (self.is_fay_mode() and aid=='xiaolin')","skip_local_memory=True"),
        ("        self._warm_task=asyncio.create_task(self._warm_welcome_cache())",
         "        self._warm_task=None;self._weather_task=None\n        return\n        self._warm_task=asyncio.create_task(self._warm_welcome_cache())"),
        ("    async def refresh_fay_state(self,max_age=0):",
         "    async def refresh_fay_state(self,max_age=0):\n        return self.fay_summary()"),
        ("        scope=request.query.get('scope','default')",
         """        if request.remote!='127.0.0.1' or request.query.get('scope')!='m31':raise web.HTTPForbidden()
        scope='m31'"""),
        ("                        if kind=='client_latency':",
         """                        if kind=='m31':
                            if data.get('arm') not in ('legacy','m3') or session.playback_active:raise RuntimeError('arm')
                            await session.start()
                            session.awake=True
                            session.wake_listening=False
                            session.m31=data['arm']
                            await session.emit('armed',arm=session.m31)
                        elif kind=='client_latency':"""),
        ("    origin=request.headers.get('Origin')",
         """    if request.path not in ('/api/health','/api/rtc-config','/api/offer','/ws','/','/demo.js'):raise web.HTTPForbidden()
    origin=request.headers.get('Origin')"""),
        ("            text=str(recognized.get('text') or '').strip()\n            if epoch!=self.wake_epoch or self.closed or not self.is_fay_mode():return",
         """            text=str(recognized.get('text') or '').strip()
            if epoch!=self.wake_epoch or self.closed or not self.is_fay_mode():return""")
    ])
    path=folder/"fay_bridge.py"
    original=path.read_text()
    start=original.index("            kb_res = await session.gateway.router.search('knowledge', text")
    end=original.index("\n",start)+1
    gen=original.index("            reply = ''",end)
    done=original.index("            if not reply:",gen)
    tts="            pcm = await synthesize_fallback_pcm16k(reply, voice='Bellona')"
    edit("fay_bridge.py",[
        (original[start:end],"""            from m31_runtime import lookup, audio
            t0 = time.monotonic()
            kb_res = await lookup(session, turn, text)
            t1 = time.monotonic()
            if session.turn is not turn or turn.get('cancelled'):
                return
"""),
        (original[gen:done],"""            if kb_res.get('route')=='faq':
                reply=kb_res['matches'][0]['content']
            else:
"""+textwrap.indent(original[gen:done],"    ")),
        (tts,"""            t2=time.monotonic()
            pcm, hit = await audio(reply,kb_res,synthesize_fallback_pcm16k)
            t3=time.monotonic()
            await session.emit("m31_timing",arm=session.m31,route=kb_res.get("route","legacy"),
                status=kb_res.get("status"),cache=kb_res.get("cache",False),audio_cache=hit,
                rank=kb_res.get("rank"),hits=len(kb_res.get("matches",[])),
                kb_ms=round((t1-t0)*1000,2),llm_ms=round((t2-t1)*1000,2),tts_ms=round((t3-t2)*1000,2))""")
    ])
