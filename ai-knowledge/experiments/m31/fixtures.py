"""Convert offline Mandarin speech to the 16 kHz test input. Remove only edge silence."""
import audioop, json, hashlib, wave
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]/'output/knowledge-m31'
QUESTIONS = [
  "今天天气真好",
  "示例馆在哪里",
  "示例馆有多少展项",
  "示例馆问题37",
  "示例馆问题30",
  "示例馆样本QU06",
  "示例馆问题07",
  "示例馆样本QU08",
  "示例馆样本QU09",
  "示例馆问题13",
  "示例馆问题50",
  "示例馆问题27",
  "示例馆样本QU13",
  "示例馆样本QU14",
  "示例馆有多大"
]

if __name__=="__main__":
    clips=[]
    for i,q in enumerate(QUESTIONS):
        with wave.open(str(ROOT/f"q{i}.wav"),"rb") as w:
            assert w.getnchannels()==1 and w.getsampwidth()==2
            audio=audioop.ratecv(w.readframes(w.getnframes()),2,1,w.getframerate(),16000,None)[0]
        audio=audioop.mul(audio,2,min(3,30000/audioop.max(audio,2)))
        active=[i for i in range(0,len(audio),320) if audioop.rms(audio[i:i+320],2)>320]
        audio=bytes(3200)+audio[active[0]:active[-1]+320]
        (ROOT/f"q{i}.pcm").write_bytes(audio)
        clips.append(dict(question=q,ms=len(audio)/32,sha256=hashlib.sha256(audio).hexdigest()))
    (ROOT/'clips.json').write_text(json.dumps(clips,ensure_ascii=False,indent=2),encoding='utf8')
