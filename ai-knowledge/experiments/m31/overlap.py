"""Only for the isolated lab. Try ASR once on silence, wait for final VAD before use."""
from pathlib import Path
import shutil

lab=Path(__file__).resolve().parent
assert lab==Path('/opt/xiaolin/evaluations/knowledge-m31-01a29d0a')
base=lab/'formal/avatar-2d/experiments/qwen-realtime-v2'
gateway=base/'gateway50.py'
bridge=base/'fay_bridge.py'
guard=base/'guard.py'
assert not guard.exists()
updates={guard:(lab/'guard.py').read_text()}
def change(path,pairs):
    assert path==path.resolve() and path.stat().st_nlink==1
    code=path.read_text()
    for a,b in pairs:
        assert code.count(a)==1,a
        code=code.replace(a,b)
    compile(code,str(path),"exec")
    updates[path]=code

change(bridge,[
('            close_timeout=2,','            close_timeout=.12 if on_chunk else 2,'),
('self.silence + 1e-6 >= self.silence_limit','self.silence + 1e-6 >= (max(.6,self.silence_limit) if self.seconds-self.silence<1.0 else self.silence_limit)'),
('            if kb_res.get("route")=="ack":','''            from guard import missing_contact
            if session.m31=="m3" and missing_contact(text,kb_res.get("matches",[])):
                reply="现有资料无法核实联系电话。"
                kb_res=dict(kb_res,route="abstain")
            elif kb_res.get("route")=="ack":''')])
change(gateway,[
('self.barge_in_preroll=PcmTail(500)','self.barge_in_preroll=PcmTail(1100)'),
("""            if db<cfg.get('barge_in_db_threshold',-24):
                self.barge_in_streak_ms=0.0;self.barge_in_preroll.clear()
                return
            self.barge_in_preroll.append(raw)""","""            self.barge_in_preroll.append(raw)
            if db<cfg.get('barge_in_db_threshold',-24):
                self.barge_in_streak_ms=0.0
                return"""),
('        started,utterance=self.fay_voice.feed(raw)', '''        started,utterance=self.fay_voice.feed(raw)
        voice=self.fay_voice
        if started:
            self._attempted=False
            self._asr=None
        if voice.active and getattr(self,"m31",None)=="m3":
            if not voice.silence and getattr(self,"_asr",None):
                self._asr.cancel()
                self._asr=None
            if (voice.silence>=.12 and voice.seconds>=1.0 and voice.speech>=.25
                    and not getattr(self,"_attempted",True)):
                self._attempted=True
                self._asr=asyncio.create_task(self._early_asr(b"".join(voice.parts)))'''),
('            self.background_task(self._handle_fay_utterance(utterance,self.wake_epoch,item_id))','''            pending=getattr(self,"_asr",None)
            self._asr=None
            self.background_task(self._handle_fay_utterance(utterance,self.wake_epoch,item_id,pending))'''),
('    async def _handle_fay_utterance(self,pcm,epoch,item_id):','''    async def _early_asr(self,pcm):
        try:
            return await self._read_transcript(pcm)
        except Exception:
            return None
    async def _read_transcript(self,pcm):
        async with self.gateway.http.post('http://127.0.0.1:8780/transcribe',data=wav_bytes(pcm),
                headers={'X-Avatar-ASR':'1','Content-Type':'audio/wav'},timeout=aiohttp.ClientTimeout(total=20)) as response:
            response.raise_for_status()
            return await response.json()
    async def _handle_fay_utterance(self,pcm,epoch,item_id,pending=None):'''),
("""            async with self.gateway.http.post('http://127.0.0.1:8780/transcribe',data=wav_bytes(pcm),
                    headers={'X-Avatar-ASR':'1','Content-Type':'audio/wav'},timeout=aiohttp.ClientTimeout(total=20)) as response:
                response.raise_for_status();recognized=await response.json()
            text=str(recognized.get('text') or '').strip()
            if epoch!=self.wake_epoch""","""            recognized=await pending if pending else None
            if not recognized or not str(recognized.get('text') or '').strip():
                recognized=await self._read_transcript(pcm)
            text=str(recognized.get('text') or '').strip()
            if epoch!=self.wake_epoch""")])
backup=lab/'before-overlap'
backup.mkdir()
for p,data in updates.items():
    if p.exists():shutil.copyfile(p,backup/p.name)
    p.write_text(data)
print("changed",len(updates))
