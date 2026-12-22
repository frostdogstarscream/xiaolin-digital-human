"""Start the blue-green candidate container xiaolin-formal50-multi-avatar on port 8775/8776 and wait for /api/health == ready."""
import json
import subprocess
import time
import urllib.request
from pathlib import Path

record = json.loads(Path("/opt/xiaolin/deployment/multi-avatar-release.json").read_text(encoding="utf-8"))
release = Path(record["release"])
info = json.loads((release / "previous-container.json").read_text(encoding="utf-8"))

assert (release / "material-cache/complete.json").exists(), "Xiaolin material cache missing"
assert (release / "material-cache-peizong/complete.json").exists(), "Peizong material cache missing"
assert (release / "dit-v2-assets/xiaolin_dit_student256_full_best.pth").exists(), "Xiaolin DiT-v2 weights missing"
assert (release / "dit-v2-assets-peizong/peizong_v2_dit_student256_v5_best.pth").exists(), "Peizong DiT-v2 weights missing"

subprocess.run(["docker", "rm", "-f", record["container"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

args = [
    "docker", "run", "-d",
    "--name", record["container"],
    "--restart", "no",
    "--network", "host",
    "--device", "nvidia.com/gpu=" + record["formal_gpu"],
    "--shm-size", "2g",
]
overridden = (
    "QWEN_DEMO_PORT=",
    "QWEN_STATE_DIR=",
    "XIAOLIN_MATERIAL_CACHE=",
    "XIAOLIN_DIT_V2_DIR=",
    "PEIZONG_MATERIAL_CACHE=",
    "PEIZONG_DIT_V2_DIR=",
    "TRANSFORMERS_OFFLINE=",
    "XIAOLIN_FAY_URL=",
    "XIAOLIN_FAY_MCP_URL=",
    "XIAOLIN_FAY_WS_URL=",
)
for value in info["Config"]["Env"]:
    if not any(value.startswith(prefix) for prefix in overridden):
        args += ["-e", value]

for value in [
    f"QWEN_DEMO_PORT={record['port']}",
    "QWEN_STATE_DIR=/formal/state",
    "XIAOLIN_MATERIAL_CACHE=/formal/material-cache",
    "XIAOLIN_DIT_V2_DIR=/formal/dit-v2-assets",
    "PEIZONG_MATERIAL_CACHE=/formal/material-cache-peizong",
    "PEIZONG_DIT_V2_DIR=/formal/dit-v2-assets-peizong",
    "TRANSFORMERS_OFFLINE=1",
    "XIAOLIN_FAY_URL=http://127.0.0.1:5000",
    "XIAOLIN_FAY_MCP_URL=http://127.0.0.1:5010",
    "XIAOLIN_FAY_WS_URL=ws://127.0.0.1:10002",
]:
    args += ["-e", value]

for mount in info["Mounts"]:
    if mount["Destination"] != "/formal":
        args += ["-v", mount["Source"] + ":" + mount["Destination"] + ("" if mount["RW"] else ":ro")]

args += [
    "-v", str(release) + ":/formal",
    "-w", "/formal/avatar-2d",
    info["Config"]["Image"],
    "python", "/formal/avatar-2d/experiments/qwen-realtime-v2/gateway50.py",
]
cid = subprocess.check_output(args, text=True).strip()
print("CANDIDATE_STARTED", cid, flush=True)

url = f"http://127.0.0.1:{record['port']}/api/health"
deadline = time.monotonic() + 180
while True:
    try:
        with urllib.request.urlopen(url, timeout=4) as resp:
            health = json.load(resp)
            if health.get("status") == "ready":
                print("CANDIDATE_READY", json.dumps(health, ensure_ascii=False), flush=True)
                break
    except Exception:
        if time.monotonic() >= deadline:
            logs = subprocess.check_output(["docker", "logs", "--tail", "80", record["container"]], text=True, stderr=subprocess.STDOUT)
            raise RuntimeError(f"Candidate health timeout on {url}:\n{logs}")
    time.sleep(1.0)
