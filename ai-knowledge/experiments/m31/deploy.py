"""Stage only inside an independent evaluation directory. No active routing or Fay changes."""
from pathlib import Path
import json,os,shutil,socket,sqlite3,subprocess
from overlay import patch

base=Path('/opt/xiaolin')
lab=Path(__file__).resolve().parent
assert lab==base/'evaluations/knowledge-m31-01a29d0a'
os.chdir(lab)
os.umask(0o077)
m3=base/'evaluations/knowledge-m3-01a29d0a'
src=base/'releases/formal50-multi-avatar-c3bc93cdffcd'
peizong=base/'releases/formal50-multi-avatar-20261217-101122'
formal=lab/'formal'
state=formal/'state'
ipc=lab/'ipc'
gateway="ak-m31-peizong-01a29d0a"
reader="ak-m31-reader-01a29d0a"

def docker(*args):
    return subprocess.check_output(["docker",*map(str,args)],text=True).strip()

info=json.loads(docker("inspect","xiaolin-formal50-multi-avatar-c3bc93cdffcd"))[0]
assert any(m["Source"]==str(src) and m["Destination"]=="/formal" for m in info["Mounts"])
assert not formal.exists()
with socket.socket() as s:s.bind(("127.0.0.1",18771))
for name in (reader,gateway):
    assert not docker("ps","-aq","--filter","name=^/"+name+"$")
a=formal/"avatar-2d"
formal.mkdir()
a.mkdir()
for d in ["experiments","service"]:
    shutil.copytree(src/"avatar-2d"/d,a/d,symlinks=True,ignore=shutil.ignore_patterns("__pycache__","*.log","*.sqlite*","*.pcm"))
for d in ["assets","models","tools","runtime"]:
    (a/d).symlink_to("/eval/avatar-2d/"+d)
(a/"outputs").mkdir()
shutil.copyfile(src/"avatar-2d/source-manifest.json",a/"source-manifest.json")
q=a/"experiments/qwen-realtime-v2"
shutil.copyfile("m31_runtime.py",q/"m31_runtime.py")
patch(lab)
state.mkdir()
(state/"personas").mkdir()
shutil.copyfile(peizong/"state/personas/peizong.json",state/"personas/peizong.json")
settings=dict(avatar_id="peizong",dialogue_mode="fay_agent",lipsync_backend="wav2lip",
              memory_enabled=False,knowledge_enabled=True,mcp_enabled=False,gestures_enabled=True,
              vad_silence_ms=600,vad_threshold=.45,barge_in_enabled=True,barge_in_db_threshold=-32,idle_timeout_seconds=120)
(state/"settings.json").write_text(json.dumps(settings))
rows=json.loads(Path("legacy.json").read_bytes())
assert len(rows)==10
with sqlite3.connect(state/"capabilities_peizong.sqlite3") as db:
    db.execute("CREATE TABLE documents(id TEXT PRIMARY KEY,kind TEXT,user TEXT,title TEXT,content TEXT,model TEXT,vector TEXT,created REAL,turn_id TEXT)")
    db.executemany("INSERT INTO documents VALUES(:id,'knowledge',:user,:title,:content,:model,:vector,:created,NULL)",rows)
ipc.mkdir()
(lab/"reader").mkdir()
shutil.copyfile("reader.py",lab/"reader/reader.py")
shutil.copyfile(m3/"eval30/tenant.json",lab/"reader/tenant.json")
def mount(path,to,rw=False):
    assert Path(path).exists(),path
    return ["-v",str(path)+":"+to+(":rw" if rw else ":ro")]
cmd=["run","--pull=never","-d","--name",reader,"--restart=no","--network","container:ak-m3-pg-01a29d0a",
     "--cpus=2","--memory=1500m","--cap-drop","ALL","--read-only","--security-opt","no-new-privileges"]
cmd+=mount(m3/"eval30/ai-knowledge","/lab/ai-knowledge")+mount(m3/"reader","/lab/output")
cmd+=mount(m3/"output/knowledge-m3-local/models","/lab/output/knowledge-m3-local/models")
cmd+=mount(lab/"reader","/lab/runner")+mount(m3/"lib","/deps")+mount(ipc,"/ipc",True)
cmd+=["-w","/lab/runner","-e","PYTHONPATH=/deps:/lab/ai-knowledge/src:/lab/ai-knowledge/tools","-e","OPENBLAS_NUM_THREADS=1",
      "python:3.12-slim-bookworm","python","-B","reader.py"]
(lab/"reader.id").write_text(docker(*cmd))
gpu=subprocess.check_output(['nvidia-smi','-i','0','--query-gpu=uuid,memory.free,utilization.gpu','--format=csv,noheader,nounits'],text=True).strip().split(', ')
assert int(gpu[1])>8500 and int(gpu[2])<40
cmd=["run","-d","--name",gateway,"--pull=never","--restart=no","--network","host","--device","nvidia.com/gpu="+gpu[0],
     "--shm-size","2g","--memory","16g","--cpus","6","--security-opt","no-new-privileges"]
env=dict(XIAOLIN_ONLY="0",QWEN_STATE_DIR="/formal/state",QWEN_DEMO_PORT="18771",QWEN_DEMO_ORIGIN="http://127.0.0.1:18771",
         MULTI_AVATAR_RELEASE_ID="m31-peizong",XIAOLIN_FAY_URL="http://127.0.0.1:1",XIAOLIN_FAY_MCP_URL="http://127.0.0.1:1",
         XIAOLIN_FAY_WS_URL="ws://127.0.0.1:1",PYTHONDONTWRITEBYTECODE="1",XIAOLIN_SEED_VERIFIED="0")
for item in info["Config"]["Env"]:
    k,v=item.split("=",1)
    if k not in env and k not in ("XIAOLIN_SEED_KEY","CUDA_VISIBLE_DEVICES"):
        env[k]=v
for k,v in env.items():cmd+=["-e",k+"="+v]
for old in info["Mounts"]:
    if old["Destination"] not in ("/formal","/run/secrets/seeduplex.key"):
        cmd+=mount(old["Source"],old["Destination"])
cmd+=mount(formal,"/formal",True)+mount(ipc,"/ipc")
for sub in ("material-cache","dit-v2-assets","material-cache-peizong","dit-v2-assets-peizong"):
    (formal/sub).mkdir()
    cmd+=mount((peizong if sub.endswith("peizong") else src)/sub,"/formal/"+sub)
cmd+=["-w","/formal/avatar-2d",info["Image"],"python","/formal/avatar-2d/experiments/qwen-realtime-v2/gateway50.py"]
try:
    cid=docker(*cmd)
except subprocess.CalledProcessError as exc:
    raise RuntimeError("Candidate docker run failed") from None
(lab/"candidate.id").write_text(cid)
print(gateway,cid[:12],gpu[0][:12])
