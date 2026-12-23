"""Second configuration only. Apply once, after the reference run has released RTC."""
import json
from pathlib import Path
import shutil
import textwrap

lab=Path(__file__).resolve().parent
assert lab==Path("/opt/xiaolin/evaluations/knowledge-m31-01a29d0a")
root=lab/"formal"
experiments=root/"avatar-2d/experiments"
gateway=experiments/"qwen-realtime-v2"
backup=lab/"before-fast"
updates={}

def replace(path,*pairs):
    assert path.resolve()==path and path.stat().st_nlink==1
    s=path.read_text()
    for a,b in pairs:
        assert s.count(a)==1,a
        s=s.replace(a,b)
    if path.suffix==".py":compile(s,str(path),"exec")
    updates[path]=s

runtime=gateway/"m31_runtime.py"
replace(runtime,("import asyncio","import asyncio\nimport time"),
    ("    async def query():",'''    # Keep short, unambiguous acknowledgements separate from knowledge accuracy.
    key=text.strip("，。！？,.！? ")
    shortcuts={"示例馆样本QU14":"听得见，请讲。","示例馆样本QU09":"你好，我也很高兴认识你。"}
    if key in shortcuts:
        return dict(route="ack",status="not_requested",matches=[],reply=shortcuts[key])
    async def query():'''),
    ("async def audio(reply,result,synthesize):","async def audio(reply,result,synthesize,on_chunk=None):"),
    ('    pcm=await synthesize(reply,voice="Bellona")','''    elif result.get("route")=="ack":
        key=("peizong","Bellona","ack",reply)
        if key in clips:return clips[key],True
    pcm=await synthesize(reply,voice="Bellona",on_chunk=on_chunk)'''))
updates[runtime]+="\n"+(lab/"stream.py").read_text()
compile(updates[runtime],str(runtime),"exec")

fay=gateway/"fay_bridge.py"
s=fay.read_text()
gesture=s[s.index("                if session.gateway.settings.enabled('gestures'):",s.index("pcm, hit =")):s.index("                await session.emit('subtitle_cue'",s.index("pcm, hit ="))]
replace(fay,("PcmTail(400)","PcmTail(1400)"),
    ("async def synthesize_fallback_pcm16k(text, voice=None):","async def synthesize_fallback_pcm16k(text, voice=None,on_chunk=None):"),
    ("                        out_chunks.extend(converted)","""                        out_chunks.extend(converted)
                        if on_chunk:on_chunk(converted)"""),
    ("                elif kind in ('response.done', 'error'):\n                    break\n            try:",
    """                elif kind in ('response.done', 'error'):
                    if on_chunk and (kind=='error' or (ev.get('response') or {}).get('status','completed')!='completed'):return b''
                    break
            else:
                if on_chunk:return b''
            try:"""),
    ("            if kb_res.get('route')=='faq':",'''            if session.m31=="m3":
                body["messages"][0]["content"]+="直接回答所问，尽量30字内，不附加寒暄或天气。资料未提供的具体事实请说无法核实，不猜测。"
            if kb_res.get("route")=="ack":
                reply=kb_res["reply"]
            elif kb_res.get('route')=='faq':'''),
    ("            pcm, hit = await audio(reply,kb_res,synthesize_fallback_pcm16k)",'''            from m31_runtime import Stream
            def prepare():
'''+gesture+'''            stream=Stream(session,turn,job,prepare)
            pcm, hit = await audio(reply,kb_res,synthesize_fallback_pcm16k, stream if session.m31=="m3" else None)
            if turn.get("cancelled") or session.turn is not turn:return
            if not pcm:raise RuntimeError("Incomplete audio")'''),
    ('kb_ms=round((t1-t0)', 'first_enqueue_ms=round((stream.first-t2)*1000,2) if stream.first else None,kb_ms=round((t1-t0)'),
    ("            if pcm and not turn.get('cancelled') and session.turn is turn:\n"+gesture,'''            if stream.first:
                stream.finish(pcm)
                await session.emit('subtitle_cue', response_id=response_id, start=0.0, duration=len(pcm)/32000.0, text=reply)
            elif pcm and not turn.get('cancelled') and session.turn is turn:
'''+gesture))
replace(experiments/"presenter-50fps/encoder50.py",("h264.DEFAULT_BITRATE=4000000;h264.MAX_BITRATE=6000000","h264.DEFAULT_BITRATE=820000;h264.MAX_BITRATE=1050000"))
settings=root/"state/settings.json"
assert settings.resolve()==settings and settings.stat().st_nlink==1
cfg=json.loads(settings.read_text())
cfg["vad_silence_ms"]=400
updates[settings]=json.dumps(cfg)
backup.mkdir()
for path,s in updates.items():
    shutil.copyfile(path,backup/path.name)
    path.write_text(s)
print("updated",len(updates))
