"""Atomically cut over https://192.0.2.94:6444/ (xiaolin-nginx-1) onto validated xiaolin-formal50-multi-avatar while keeping 1-command rollback."""
import json
import subprocess
import urllib.request
from pathlib import Path

BASE = Path("/opt/xiaolin")
record = json.loads((BASE / "deployment/multi-avatar-release.json").read_text(encoding="utf-8"))
release = Path(record["release"])
port = record["port"]
prev_port = record["previous_port"]

validation = json.loads((release / "validation-multi-avatar.json").read_text(encoding="utf-8"))
assert validation["status"] == "PASSED", validation

url_base = f"http://127.0.0.1:{port}"
with urllib.request.urlopen(url_base + "/api/health", timeout=5) as response:
    health = json.load(response)
assert health["status"] == "ready" and set(health.get("avatars", [])) == {"xiaolin", "peizong"}, health

nginx = BASE / "releases/20261110-ports/deployment/nginx.conf"
old_nginx_src = nginx.read_text(encoding="utf-8")
old_directive = f"proxy_pass http://127.0.0.1:{prev_port};"
new_directive = f"proxy_pass http://127.0.0.1:{port};"
assert old_directive in old_nginx_src, f"Expected {old_directive} in nginx.conf"
nginx.write_text(old_nginx_src.replace(old_directive, new_directive), encoding="utf-8")

try:
    subprocess.run(["docker", "exec", "xiaolin-nginx-1", "nginx", "-t"], check=True)
    subprocess.run(["docker", "update", "--restart=unless-stopped", record["container"]], check=True)
    subprocess.run(["docker", "exec", "xiaolin-nginx-1", "nginx", "-s", "reload"], check=True)
except Exception:
    nginx.write_text(old_nginx_src, encoding="utf-8")
    subprocess.run(["docker", "exec", "xiaolin-nginx-1", "nginx", "-s", "reload"], check=True)
    subprocess.run(["docker", "update", "--restart=no", record["container"]], check=True)
    raise

control = BASE / "deployment/control-current.sh"
if control.exists():
    control.write_text(
        control.read_text(encoding="utf-8").replace(record["previous_container"], record["container"]),
        encoding="utf-8",
    )

subprocess.run(["docker", "update", "--restart=no", record["previous_container"]], check=True)
subprocess.run(["docker", "stop", "-t", "45", record["previous_container"]], check=True)

runtime_path = BASE / "deployment/current-runtime.json"
runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
for key in ["retained", "retired"]:
    if isinstance(runtime.get(key), list):
        runtime[key] = [record["container"] if v == record["previous_container"] else v for v in runtime[key]]
runtime["retired"] = list(
    dict.fromkeys([v for v in runtime.get("retired", []) if v != record["container"]] + [record["previous_container"]])
)
runtime.update(
    formal_fps=50,
    formal_release=record["release"],
    formal_container=record["container"],
    formal_lipsync="wav2lip",
    multi_avatar_enabled=True,
    avatars=["xiaolin", "peizong"],
    peizong_material_version=record["peizong_material_version"],
)
runtime_path.write_text(json.dumps(runtime, indent=2, ensure_ascii=False), encoding="utf-8")

(release / "activated.json").write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
print("FORMAL_6444_MULTI_AVATAR_ACTIVATED", json.dumps(record, ensure_ascii=False))
