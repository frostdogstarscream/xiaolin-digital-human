"""Stage /opt/xiaolin/releases/formal50-multi-avatar-<ts> with Xiaolin + Peizong zero-drop hot switching."""
import datetime
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

BASE = Path("/opt/xiaolin")
PKG = Path("/opt/xiaolin/peizong-v2/multi_avatar_pkg")
PEIZONG_SRC = Path("/opt/xiaolin/peizong-v2")
EVAL_KB_DIR = Path("/opt/xiaolin/evaluations/presenter-v2-1080/avatar-2d/runtime/qwen-realtime-v2")

assert (PEIZONG_SRC / "material-cache/complete.json").exists(), "Peizong 50fps cache not ready!"
assert (PEIZONG_SRC / "peizong_v2_dit_student256_v5_best.pth").exists(), "Peizong DiT-v2 ckpt missing!"
assert (PEIZONG_SRC / "peizong_v2_closed_whisper_5579.npy").exists(), "Peizong closed whisper missing!"

runtime_current = json.loads((BASE / "deployment/current-runtime.json").read_text(encoding="utf-8"))
source_release = Path(runtime_current.get("formal_release") or "/opt/xiaolin/releases/formal50-dit-v2-fay-20261117-131220")
previous_container = runtime_current.get("formal_container") or "xiaolin-formal50-dit-v2-fay"

nginx_path = BASE / "releases/20261110-ports/deployment/nginx.conf"
nginx_src = nginx_path.read_text(encoding="utf-8")
m_port = re.search(r"proxy_pass\s+http://127\.0\.0\.1:(877\d);", nginx_src)
assert m_port, "Could not parse current upstream port from nginx.conf"
previous_port = int(m_port.group(1))
candidate_port = 8775 if previous_port != 8775 else 8776

ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
release = BASE / "releases" / f"formal50-multi-avatar-{ts}"
root = release / "avatar-2d"
root.mkdir(parents=True)

for name in ["qwen-realtime-v2", "presenter-v2-1080", "presenter-50fps"]:
    shutil.copytree(
        source_release / "avatar-2d/experiments" / name,
        root / "experiments" / name,
        ignore=shutil.ignore_patterns("__pycache__", "*.before-*"),
    )

# Real writable copy of service/ (so gesture_planner.py supports explain-emphasize)
shutil.copytree(
    BASE / "current/avatar-2d/service",
    root / "service",
    ignore=shutil.ignore_patterns("__pycache__"),
)

for name in ["assets", "runtime", "models", "tools", "outputs"]:
    (root / name).symlink_to("/eval/avatar-2d/" + name, target_is_directory=True)
shutil.copy2(source_release / "avatar-2d/source-manifest.json", root / "source-manifest.json")

# Apply upgraded multi-avatar package files
shutil.copy2(PKG / "service/gesture_planner.py", root / "service/gesture_planner.py")
for fname in ("engine50.py", "render50.py"):
    shutil.copy2(PKG / "presenter-50fps" / fname, root / "experiments/presenter-50fps" / fname)
for fname in ("wake_gate.py", "provider.py", "capabilities.py", "fay_bridge.py", "gateway50.py", "index.html", "demo.js"):
    shutil.copy2(PKG / "qwen-realtime-v2" / fname, root / "experiments/qwen-realtime-v2" / fname)


def _link_or_copy(src_file, dst_file):
    try:
        os.link(src_file, dst_file)
    except OSError:
        shutil.copy2(src_file, dst_file)


# Zero-copy hardlinks for both 50fps caches (no cross-mount symlink issues inside /formal)
shutil.copytree((source_release / "material-cache").resolve(), release / "material-cache", copy_function=_link_or_copy)
shutil.copytree((PEIZONG_SRC / "material-cache").resolve(), release / "material-cache-peizong", copy_function=_link_or_copy)

# DiT-v2 assets for both avatars
shutil.copytree((source_release / "dit-v2-assets").resolve(), release / "dit-v2-assets", ignore=shutil.ignore_patterns("__pycache__"))
pz_dit = release / "dit-v2-assets-peizong"
pz_dit.mkdir(parents=True, exist_ok=True)
shutil.copy2(PEIZONG_SRC / "peizong_v2_dit_student256_v5_best.pth", pz_dit / "peizong_v2_dit_student256_v5_best.pth")
shutil.copy2(PEIZONG_SRC / "peizong_v2_closed_whisper_5579.npy", pz_dit / "peizong_v2_closed_whisper_5579.npy")
shutil.copy2(PEIZONG_SRC / "assets/profile.json", pz_dit / "profile.json")
shutil.copy2(PEIZONG_SRC / "xiaolin_student256_gan.py", pz_dit / "xiaolin_student256_gan.py")

# State directory: isolated Peizong KB + preserved Xiaolin KB + personas + wake map
state_dir = release / "state"
state_dir.mkdir(mode=0o700)
prev_settings = json.loads((source_release / "state/settings.json").read_text(encoding="utf-8"))
prev_settings["avatar_id"] = "xiaolin"
prev_settings["lipsync_backend"] = "wav2lip"
prev_settings["dialogue_mode"] = "qwen_realtime"
prev_settings["mcp_enabled"] = True
prev_settings["knowledge_enabled"] = True
prev_settings["memory_enabled"] = True
prev_settings["gestures_enabled"] = True
prev_settings["revision"] = int(prev_settings.get("revision", 1)) + 1
(state_dir / "settings.json").write_text(json.dumps(prev_settings, indent=2, ensure_ascii=False), encoding="utf-8")

(state_dir / "capabilities.sqlite3").symlink_to("/eval/avatar-2d/runtime/qwen-realtime-v2/capabilities.sqlite3")
EVAL_KB_DIR.mkdir(parents=True, exist_ok=True)
pz_kb_host = EVAL_KB_DIR / "capabilities_peizong.sqlite3"
pz_kb_host.touch(exist_ok=True)
(state_dir / "capabilities_peizong.sqlite3").symlink_to("/eval/avatar-2d/runtime/qwen-realtime-v2/capabilities_peizong.sqlite3")

(state_dir / "avatar_wake_words.json").write_text(
    json.dumps(
        {
            "xiaolin": prev_settings.get("wake_word", "小霖小霖"),
            "peizong": "你好范总，范总你好，范晓晴，范总",
        },
        ensure_ascii=False,
        indent=2,
    ),
    encoding="utf-8",
)
personas_dir = state_dir / "personas"
personas_dir.mkdir(mode=0o700, exist_ok=True)
(personas_dir / "peizong.json").write_text(
    json.dumps(
        {
            "name": "范晓晴",
            "gender": "女",
            "job": "你是示例馆数字讲解员范晓晴。请用中文简洁回答，不输出 JSON 或命令。",
            "position": "示例角色甲",
            "goal": "为访客介绍已授权的示例内容",
            "hobby": "阅读",
            "additional": "使用简短自然的中文回答。不要输出 JSON 或命令。",
        },
        ensure_ascii=False,
        indent=2,
    ),
    encoding="utf-8",
)

# Backups for 1-command rollback
shutil.copy2(nginx_path, release / "previous-nginx.conf")
for name in ["control-current.sh", "current-runtime.json", "formal50-candidate.json"]:
    p = BASE / "deployment" / name
    if p.exists():
        shutil.copy2(p, release / ("previous-" + name))

info = json.loads(subprocess.check_output(["docker", "inspect", previous_container], text=True))[0]
(release / "previous-container.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
(release / "previous-container.json").chmod(0o600)

record = dict(
    release=str(release),
    previous_release=str(source_release),
    previous_container=previous_container,
    previous_port=previous_port,
    container="xiaolin-formal50-multi-avatar",
    port=candidate_port,
    formal_gpu=runtime_current.get("formal_gpu") or "GPU-d83c041f-3543-6c67-faf0-23f3d1910f44",
    peizong_material_version="rife426-peizong-v2-50fps-v5",
    xiaolin_material_version="rife-dit-v2",
)
(BASE / "deployment/multi-avatar-release.json").write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
print("STAGED_MULTI_AVATAR_RELEASE:", json.dumps(record, ensure_ascii=False))
