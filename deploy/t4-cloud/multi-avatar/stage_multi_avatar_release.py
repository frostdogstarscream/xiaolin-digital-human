"""Prepare an isolated release. Never remove a container or reconfigure Nginx."""
import argparse
import json
import os
import re
import shutil
import sqlite3
import uuid
from pathlib import Path

import release_guard as guard

BASE = guard.BASE
PEIZONG_SRC = BASE / "peizong-v2"
PKG = PEIZONG_SRC / "multi_avatar_pkg"
EVAL_KB_DIR = BASE / "evaluations/presenter-v2-1080/avatar-2d/runtime/qwen-realtime-v2"


def candidate_gpu(runtime):
    """Pin new candidates independently of the previous, possibly frozen, release."""
    policy = guard.DEPLOY / "xiaolin-candidate-gpu.json"
    if policy.is_symlink():
        raise ValueError("Unexpected GPU policy symlink")
    if not policy.exists():
        return runtime.get("formal_gpu") or "GPU-d83c041f-3543-6c67-faf0-23f3d1910f44"
    config = guard.read(policy)
    gpu = config.get("gpu_uuid") if isinstance(config, dict) else None
    if not isinstance(gpu, str) or not re.fullmatch(r"GPU-[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}", gpu):
        raise ValueError("Expected one GPU UUID in xiaolin-candidate-gpu.json")
    return gpu


def stage(vad_ms=None, xiaolin_only=False, spare=False, kiosk=False):
    if kiosk and not xiaolin_only:raise ValueError("Kiosk requires Xiaolin only")
    if vad_ms not in (None, 300, 400, 500, 600, 900, 1100, 1300):
        raise ValueError("Unsupported candidate VAD preset")
    runtime, previous_port, info = guard.active()
    source_release = Path(runtime["formal_release"])
    draining = None
    if guard.RECORD.exists():
        latest = guard.read(guard.RECORD)
        if (latest.get("container") == runtime["formal_container"] and "previous_id" in latest
                and not (source_release / "retired.json").exists()):
            previous = json.loads(guard.docker("inspect", "--type=container", latest["previous_id"]))[0]
            if previous["State"]["Running"]:
                guard.require(spare and xiaolin_only and previous_port in (8775,8776)
                              and {latest["previous_port"],previous_port} == {8775,8776}
                              and guard.read(source_release/"activated.json")==latest,
                              "Previous release still draining")
                guard.inspect_role(latest["previous_container"],Path(latest["previous_release"]),
                                   latest["previous_port"],latest["previous_id"])
                draining = latest["previous_id"]
    guard.require(not spare or draining, "Spare port requires a verified draining release")
    key = uuid.uuid4().hex[:12]
    release = BASE / "releases" / ("formal50-multi-avatar-" + key)
    record = dict(
        release_id=key, release=str(release), container=guard.PREFIX + "-" + key,
        previous_release=str(source_release), previous_container=runtime["formal_container"],
        previous_id=info["Id"], previous_port=previous_port, port=8777 if spare else (8776 if previous_port == 8775 else 8775),
        formal_gpu=candidate_gpu(runtime),
        peizong_material_version="rife426-peizong-v2-50fps-v5",
        xiaolin_material_version="rife-dit-v2",
    )
    if draining:
        record["draining_id"] = draining
    if xiaolin_only:
        record["xiaolin_only"] = True
        if kiosk:
            record["kiosk"]=True
            import hashlib, socket
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", record["port"]))
            settings_file = source_release / "state/settings.json"
            record["source_settings_sha"] = hashlib.sha256(settings_file.read_bytes()).hexdigest()
            record["previous_restart"] = info["HostConfig"]["RestartPolicy"]["Name"] or "no"
            record["package_sha"]=hashlib.sha256((PEIZONG_SRC/"SHA256SUMS").read_bytes()).hexdigest()
        record["vad_ms"] = vad_ms if vad_ms is not None else guard.read(source_release / "state/settings.json").get("vad_silence_ms",600)
        guard.require(kiosk or (EVAL_KB_DIR / "capabilities.sqlite3").is_file(), "Missing Xiaolin database")
    guard.check(record)
    for name in ("validate_multi_avatar_release.py",) if xiaolin_only else ("material-cache/complete.json", "peizong_v2_dit_student256_v5_best.pth",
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
    for fname in ("engine50.py", "render50.py", "encoder50.py"):
        shutil.copy2(PKG / "presenter-50fps" / fname, root / "experiments/presenter-50fps" / fname)
    for fname in ("cloud_runtime.py","video_policy.py", "seed_events.py","session_lifecycle.py","turn_manager.py","kiosk_policy.py","admin.html","wake_gate.py", "provider.py", "reply_trace.py", "seeduplex.py", "capabilities.py", "fay_bridge.py", "gateway50.py", "index.html", "demo.js",
                  "human_turn_helpers.py", "log_writer.py", "performance_monitor.py", "performance_monitor.js", "capture_session.js", "fay_audio.py", "adaptive_endpoint.py", "knowledge_bridge.py", "dialogue_logger.py"):
        shutil.copy2(PKG / "qwen-realtime-v2" / fname, root / "experiments/qwen-realtime-v2" / fname)
    library = PKG / "qwen-realtime-v2/peizong_library.py"
    if library.is_file():
        shutil.copy2(library, root / "experiments/qwen-realtime-v2/peizong_library.py")

    def _link_or_copy(src_file, dst_file):
        try:
            os.link(src_file, dst_file)
        except OSError:
            shutil.copy2(src_file, dst_file)

    # Zero-copy hardlinks for both 50fps caches (no cross-mount symlink issues inside /formal)
    shutil.copytree((source_release / "material-cache").resolve(), release / "material-cache", copy_function=_link_or_copy)
    if not xiaolin_only:
        shutil.copytree((PEIZONG_SRC / "material-cache").resolve(), release / "material-cache-peizong", copy_function=_link_or_copy)

    # DiT-v2 assets for both avatars
    shutil.copytree((source_release / "dit-v2-assets").resolve(), release / "dit-v2-assets", ignore=shutil.ignore_patterns("__pycache__"))
    if not xiaolin_only:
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
    if vad_ms is not None:
        prev_settings["vad_silence_ms"] = vad_ms
    if xiaolin_only:
        if prev_settings.get("avatar_id") != "xiaolin":
            wake = source_release / "state/avatar_wake_words.json"
            prev_settings["wake_word"] = (guard.read(wake) if wake.is_file() else {}).get("xiaolin","小霖小霖")
        prev_settings["avatar_id"] = "xiaolin"
        prev_settings["dialogue_mode"] = "qwen_realtime"
        record["previous_revision"] = prev_settings.get("revision",1)
        for relative in ("welcome-cache/xiaolin", "logs"):
            old_dir = source_release / "state" / relative
            if old_dir.is_dir():
                shutil.copytree(old_dir, state_dir / relative)
        old_db = source_release / "state/dialogue_logs.sqlite3"
        if old_db.is_file():
            import contextlib
            with contextlib.closing(sqlite3.connect(old_db.as_uri()+"?mode=ro",uri=True)) as src, \
                 contextlib.closing(sqlite3.connect(state_dir / old_db.name)) as dst:
                src.backup(dst)
                guard.require(dst.execute("PRAGMA quick_check").fetchone()[0] == "ok","Invalid log backup")
    if kiosk:
        prev_settings.update(model="qwen-audio-3.1-realtime-flash",memory_enabled=False,mcp_enabled=False,
                             knowledge_enabled=True,coordinator_enabled=True)
    prev_settings.setdefault("avatar_id", "xiaolin")
    prev_settings["lipsync_backend"] = "wav2lip"
    prev_settings.setdefault("dialogue_mode", "qwen_realtime")
    prev_settings.setdefault("mcp_enabled", True)
    prev_settings.setdefault("knowledge_enabled", True)
    prev_settings.setdefault("memory_enabled", True)
    prev_settings.setdefault("gestures_enabled", True)
    prev_settings["revision"] = int(prev_settings.get("revision", 1)) + 1
    (state_dir / "settings.json").write_text(json.dumps(prev_settings, indent=2, ensure_ascii=False), encoding="utf-8")

    if not kiosk:
        (state_dir / "capabilities.sqlite3").symlink_to("/eval/avatar-2d/runtime/qwen-realtime-v2/capabilities.sqlite3")
    if not xiaolin_only:
        EVAL_KB_DIR.mkdir(parents=True, exist_ok=True)
        pz_kb_host = EVAL_KB_DIR / "capabilities_peizong.sqlite3"
        if not pz_kb_host.exists():
            pz_kb_host.touch(exist_ok=False)
        (state_dir / "capabilities_peizong.sqlite3").symlink_to("/eval/avatar-2d/runtime/qwen-realtime-v2/capabilities_peizong.sqlite3")

    (state_dir / "avatar_wake_words.json").write_text(
        json.dumps(
            {
                "xiaolin": prev_settings.get("wake_word", "小霖小霖"),
                **({} if kiosk else {"peizong": "你好范总，范总你好，范晓晴，范总"}),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    personas_dir = state_dir / "personas"
    personas_dir.mkdir(mode=0o700, exist_ok=True)
    if not kiosk:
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
    for relative in (() if kiosk else ("avatar_wake_words.json", "personas/peizong.json")):
        old = source_release / "state" / relative
        if old.is_file():
            shutil.copy2(old, state_dir / relative)

    # Keep backups inside this release, never overwrite the previous release.
    shutil.copy2(guard.NGINX, release / "previous-nginx.conf")
    for name in ["control-current.sh", "current-runtime.json", "formal50-candidate.json", "multi-avatar-release.json"]:
        p = BASE / "deployment" / name
        if p.exists():
            shutil.copy2(p, release / ("previous-" + name))

    guard.check(record)
    guard.save(release / "candidate.json", record)
    guard.save(guard.RECORD, record)
    print("STAGED", key, record["container"], record["port"])
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vad-ms", type=int, choices=(300, 400, 500, 600, 900, 1100, 1300),
                        help="Override conversation VAD only in the candidate (default: inherit)")
    parser.add_argument("--xiaolin-only", action="store_true", help="Use this payload without loading Peizong assets")
    parser.add_argument("--kiosk",action="store_true",help="Xiaolin independent M3.1 kiosk")
    parser.add_argument("--spare", action="store_true", help="Use loopback 8777 while an earlier session drains")
    args = parser.parse_args()
    if args.xiaolin_only:
        PEIZONG_SRC = Path(__file__).resolve().parent
        PKG = PEIZONG_SRC / "multi_avatar_pkg"
    with guard.locked():
        stage(args.vad_ms,args.xiaolin_only,args.spare,args.kiosk)
