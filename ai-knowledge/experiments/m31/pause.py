"""Final candidate pass. Silence carried through preroll must not count as speech."""
from pathlib import Path
import shutil

lab=Path(__file__).resolve().parent
assert lab==Path('/opt/xiaolin/evaluations/knowledge-m31-01a29d0a')
base=lab/'formal/avatar-2d/experiments/qwen-realtime-v2'
changes={}
for name,pairs in {
    "fay_bridge.py":[
        ("self.speech = self.seconds","self.speech = self.onset_streak / 16000.0"),
        ("if self.seconds-self.silence<1.0","if self.speech<.68")],
    "gateway50.py":[
        ("voice.seconds>=1.0 and voice.speech>=.25","voice.speech>=.68"),
        ("self.barge_in_streak_ms+1e-6<400.0","self.barge_in_streak_ms+1e-6<240.0")],
}.items():
    path=base/name
    assert path.resolve()==path and path.stat().st_nlink==1
    s=path.read_text()
    for a,b in pairs:
        assert s.count(a)==1,a
        s=s.replace(a,b)
    compile(s,name,"exec")
    changes[path]=s
backup=lab/'before-pause'
backup.mkdir()
for path,s in changes.items():
    shutil.copyfile(path,backup/path.name)
    path.write_text(s)
print("changed",len(changes))
