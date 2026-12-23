"""Constrain keyframe recovery time and bursts in the isolated encoder only."""
from pathlib import Path
import shutil

lab=Path(__file__).resolve().parent
assert lab==Path("/opt/xiaolin/evaluations/knowledge-m31-01a29d0a")
path=lab/"formal/avatar-2d/experiments/presenter-50fps/encoder50.py"
assert path.resolve()==path and path.stat().st_nlink==1
s=path.read_text()
for a,b in [
    ("self.codec.bit_rate=self.target_bitrate;","self.codec.gop_size=50;self.codec.bit_rate=self.target_bitrate;"),
    ("'rc-lookahead':'0'","'rc-lookahead':'0','forced-idr':'1','bufsize':'210k','maxrate':'1050k'")]:
    assert s.count(a)==1
    s=s.replace(a,b)
compile(s,str(path),"exec")
backup=lab/"before-video"
backup.mkdir()
shutil.copyfile(path,backup/path.name)
path.write_text(s)
print("encoder updated")
