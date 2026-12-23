"""Build a source-only deployment payload from this checkout, without SSH or Docker."""
import argparse
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
AVATAR = HERE.parents[2] / "avatar-2d"
SCRIPTS = (
    "release_safety.py", "rollback_xiaolin.py", "stage_multi_avatar_release.py", "start_multi_avatar_candidate.py", "release_guard.py",
    "validate_multi_avatar_release.py", "activate_multi_avatar_release.py",
    "ingest_peizong_kb.py", "demo_role_a_studio_kb_20260901.json",
)
QWEN = (
    "video_policy.py", "seed_events.py","session_lifecycle.py","turn_manager.py","kiosk_policy.py","admin.html","capabilities.py", "provider.py", "reply_trace.py", "seeduplex.py", "wake_gate.py", "fay_bridge.py", "gateway50.py",
    "index.html", "demo.js", "log_writer.py", "performance_monitor.py", "performance_monitor.js", "capture_session.js", "fay_audio.py", "adaptive_endpoint.py", "knowledge_bridge.py", "dialogue_logger.py", "human_turn_helpers.py",
)


def build(target, xiaolin_only=False):
    files = {name: HERE / name for name in SCRIPTS}
    if xiaolin_only:
        del files["ingest_peizong_kb.py"], files["demo_role_a_studio_kb_20260901.json"]
    else:
        files["peizong_qa.psv"] = HERE / "peizong_qa.psv"
        files["multi_avatar_pkg/qwen-realtime-v2/peizong_library.py"] = AVATAR / "experiments/qwen-realtime-v2/peizong_library.py"
    files["multi_avatar_pkg/service/gesture_planner.py"] = AVATAR / "service/gesture_planner.py"
    files["multi_avatar_pkg/qwen-realtime-v2/cloud_runtime.py"] = HERE.parent / "cloud_runtime.py"
    for name in ("engine50.py", "render50.py"):
        files["multi_avatar_pkg/presenter-50fps/" + name] = HERE / "presenter-50fps" / name
    files["multi_avatar_pkg/presenter-50fps/encoder50.py"] = AVATAR / "experiments/presenter-50fps/encoder50.py"
    for name in QWEN:
        files["multi_avatar_pkg/qwen-realtime-v2/" + name] = AVATAR / "experiments/qwen-realtime-v2" / name
    target.mkdir(parents=True, exist_ok=False)
    manifest = []
    for name, source in sorted(files.items()):
        data = source.read_bytes().replace(b"\r\n", b"\n")
        if name.endswith(".py"):
            compile(data, name, "exec")
        elif name.endswith(".json"):
            if len(json.loads(data)) != 10:
                raise ValueError("Expected 10 studio knowledge documents")
        elif name.endswith((".js", ".html")):
            data = data.replace(b"\n", b"\r\n")
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        manifest.append(hashlib.sha256(data).hexdigest() + "  " + name + "\n")
    (target / "SHA256SUMS").write_bytes("".join(manifest).encode())
    print("PACKAGED", len(files), target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path, help="New, unused output directory")
    parser.add_argument("--xiaolin-only", action="store_true")
    args=parser.parse_args()
    build(args.output,args.xiaolin_only)
