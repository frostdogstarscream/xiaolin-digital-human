"""Prepare an isolated release. Never remove a container or reconfigure Nginx."""
import json
import os
import shutil
import uuid
from pathlib import Path

import release_guard as guard

BASE = guard.BASE
PEIZONG_SRC = BASE / "peizong-v2"
PKG = PEIZONG_SRC / "multi_avatar_pkg"
EVAL_KB_DIR = BASE / "evaluations/presenter-v2-1080/avatar-2d/runtime/qwen-realtime-v2"


def stage():
    runtime, previous_port, info = guard.active()
    source_release = Path(runtime["formal_release"])
    if guard.RECORD.exists():
        latest = guard.read(guard.RECORD)
        if (latest.get("container") == runtime["formal_container"] and "previous_id" in latest
                and not (source_release / "retired.json").exists()):
            previous = json.loads(guard.docker("inspect", "--type=container", latest["previous_id"]))[0]
            guard.require(not previous["State"]["Running"], "Previous release still draining")
    key = uuid.uuid4().hex[:12]
    release = BASE / "releases" / ("formal50-multi-avatar-" + key)
    record = dict(
        release_id=key, release=str(release), container=guard.PREFIX + "-" + key,
        previous_release=str(source_release), previous_container=runtime["formal_container"],
        previous_id=info["Id"], previous_port=previous_port, port=8776 if previous_port == 8775 else 8775,
        formal_gpu=runtime.get("formal_gpu") or "GPU-d83c041f-3543-6c67-faf0-23f3d1910f44",
        peizong_material_version="rife426-peizong-v2-50fps-v5",
        xiaolin_material_version="rife-dit-v2",
    )
    guard.check(record)
    for name in ("material-cache/complete.json", "peizong_v2_dit_student256_v5_best.pth",
                 "peizong_v2_closed_whisper_5579.npy", "validate_multi_avatar_release.py"):
        guard.require((PEIZONG_SRC / name).is_file(), f"Missing asset: {name}")
    root = release / "avatar-2d"
    release.mkdir(mode=0o700)
    root.mkdir()

    for name in ["qwen-realtime-v2", "presenter-v2-1080", "presenter-50fps"]:
        shutil.copytree(
            source_release / "avatar-2d/experiments" / name,
            root / "experiments" / name,
            ignore=shutil.ignore_patterns("__pycache__", "*.before-*", "render50_dit_v2.py"),
        )

    # Real writable copy of service/ (so gesture_planner.py supports explain-emphasize)
    shutil.copytree(
        source_release / "avatar-2d/service",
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
    for fname in ("wake_gate.py", "provider.py", "capabilities.py", "fay_bridge.py", "gateway50.py", "index.html", "demo.js",
                  "human_turn_helpers.py", "dialogue_logger.py"):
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
    prev_settings.setdefault("avatar_id", "xiaolin")
    prev_settings["lipsync_backend"] = "wav2lip"
    prev_settings.setdefault("dialogue_mode", "qwen_realtime")
    prev_settings.setdefault("mcp_enabled", True)
    prev_settings.setdefault("knowledge_enabled", True)
    prev_settings.setdefault("memory_enabled", True)
    prev_settings.setdefault("gestures_enabled", True)
    prev_settings["revision"] = int(prev_settings.get("revision", 1)) + 1
    (state_dir / "settings.json").write_text(json.dumps(prev_settings, indent=2, ensure_ascii=False), encoding="utf-8")

    (state_dir / "capabilities.sqlite3").symlink_to("/eval/avatar-2d/runtime/qwen-realtime-v2/capabilities.sqlite3")
    EVAL_KB_DIR.mkdir(parents=True, exist_ok=True)
    pz_kb_host = EVAL_KB_DIR / "capabilities_peizong.sqlite3"
    if not pz_kb_host.exists():
        pz_kb_host.touch(exist_ok=False)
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

    shutil.copy2(PEIZONG_SRC / "validate_multi_avatar_release.py", release / "validate_multi_avatar_release.py")
    # Preserve any existing role customizations in the new state directory.
    for relative in ("avatar_wake_words.json", "personas/peizong.json"):
        old = source_release / "state" / relative
        if old.is_file():
            shutil.copy2(old, state_dir / relative)

    # Keep backups inside this release, never overwrite the previous release.
    shutil.copy2(guard.NGINX, release / "previous-nginx.conf")
    for name in ["control-current.sh", "current-runtime.json", "formal50-candidate.json"]:
        p = BASE / "deployment" / name
        if p.exists():
            shutil.copy2(p, release / ("previous-" + name))

    guard.check(record)
    guard.save(release / "candidate.json", record)
    guard.save(guard.RECORD, record)
    print("STAGED", key, record["container"], record["port"])
    return record


if __name__ == "__main__":
    with guard.locked():
        stage()
