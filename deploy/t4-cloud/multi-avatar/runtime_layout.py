"""One explicit source map for packaging and staging. Never discover files by glob."""
import hashlib
from pathlib import Path
import shutil

GATEWAY = (
    "admin.html", "index.html", "demo.js", "capture_session.js", "performance_monitor.js",
    "gateway50.py", "session_lifecycle.py", "media_session.py", "livetalking_media.py", "turn_manager.py", "kiosk_policy.py", "kiosk_page.py",
    "role_profiles.py", "provider.py", "seeduplex.py", "seed_events.py", "wake_gate.py", "adaptive_endpoint.py",
    "video_policy.py", "playback_commands.py", "voice_engine.py", "voice_input.py", "voice_policy.py", "realtime_models.py", "render_backend.py", "rtc_transport.py", "rtc_transport.js", "human_turn_helpers.py", "capabilities.py", "knowledge_bridge.py",
    "fay_audio.py", "fay_bridge.py", "dialogue_logger.py", "log_writer.py",
    "performance_monitor.py", "reply_trace.py",
)
QWEN = "qwen-realtime-v2/"
PRESENTER = "presenter-50fps/"
PACKAGE = "multi_avatar_pkg/"


def sources(*, peizong):
    """Return package-relative names and project-relative source locations."""
    cloud = "deploy/t4-cloud/"
    app = "avatar-2d/experiments/"
    files = {
        "service/gesture_planner.py": "avatar-2d/service/gesture_planner.py",
        QWEN + "cloud_runtime.py": cloud + "cloud_runtime.py",
        PRESENTER + "encoder50.py": app + PRESENTER + "encoder50.py",
    }
    for name in ("engine50.py", "render50.py", "lip_stability.py", "render_profiles.py", "render_assets.py"):
        files[PRESENTER + name] = cloud + "multi-avatar/" + PRESENTER + name
    for name in GATEWAY + (("peizong_library.py", "peizong_search.py") if peizong else ()):
        files[QWEN + name] = app + QWEN + name
    return files


def peizong_d_sources():
    """Pin the D kiosk tree, including helpers otherwise inherited from the last release."""
    files = {
        ("avatar-2d/" if name.startswith("service/") else "avatar-2d/experiments/") + name: source
        for name, source in sources(peizong=True).items()
    }
    for name in (
        "service/rtc_compat.py",
        "experiments/presenter-50fps/idle_scheduler.py",
        "experiments/presenter-50fps/motion_transitions.py",
        "experiments/presenter-v2-1080/engine_baseline.py",
        "experiments/presenter-v2-1080/live_engine_v2.py",
        "experiments/presenter-v2-1080/video_encoder.py",
    ):
        files["avatar-2d/" + name] = "avatar-2d/" + name
    for name in ("peizong_qa.psv", "demo_role_a_studio_kb_20260901.json"):
        files["state/" + name] = "deploy/t4-cloud/multi-avatar/" + name
    return files


def install(package, root, *, require_peizong):
    """Check every runtime dependency before writing any of them into a fresh stage."""
    package, root = Path(package), Path(root)
    library = package / QWEN / "peizong_library.py"
    required = sources(peizong=require_peizong or library.is_file())
    checksums = {}
    for line in (package.parent / "SHA256SUMS").read_text("utf-8").splitlines():
        digest, name = line.split("  ", 1)
        if name in checksums:
            raise ValueError("Duplicate payload entry " + name)
        checksums[name] = digest
    copies = []
    for name in required:
        src = package / name
        dst = (root if name.startswith("service/") else root / "experiments") / name
        if (src.is_symlink() or not src.resolve().is_relative_to(package.resolve())
                or dst.is_symlink() or not dst.resolve().is_relative_to(root.resolve())
                or (dst.exists() and dst.stat().st_nlink != 1)):
            raise ValueError("Unexpected runtime link " + name)
        if not src.is_file() or hashlib.sha256(src.read_bytes()).hexdigest() != checksums.get(PACKAGE + name):
            raise ValueError("Missing or changed runtime file " + name)
        copies.append((src, dst))
    for src, dst in copies:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
