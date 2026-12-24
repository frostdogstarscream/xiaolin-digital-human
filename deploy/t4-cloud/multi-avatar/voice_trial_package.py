"""Build the isolated Yang Peipei voice trial from a pinned D source archive.

This tool has no connection to running services. It deliberately preserves
the installed encoder, network and knowledge files byte for byte.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import zipfile

import runtime_layout


PROJECT = Path(__file__).resolve().parents[3]
BASELINE_ID = "aa3a7b290979"
BASELINE_SHA = "d6bbfdec2febb9f8a160f610ed9a8e722efe991abbe6fe2af7095f2595a8190b"
APP = "avatar-2d/experiments/"
GW = APP + runtime_layout.QWEN
RENDER = APP + runtime_layout.PRESENTER
# Changes since the D archive include the preceding role isolation phase.
OVERLAY = frozenset(GW + name for name in (
    "role_profiles.py", "capabilities.py", "provider.py", "gateway50.py",
    "demo.js", "capture_session.js", "voice_engine.py", "voice_input.py",
    "voice_policy.py", "realtime_models.py", "seeduplex.py", "turn_manager.py", "playback_commands.py",
    "rtc_transport.py", "rtc_transport.js", "performance_monitor.py", "performance_monitor.js",
    "peizong_library.py", "kiosk_policy.py", "peizong_search.py", "render_backend.py", "session_lifecycle.py", "fay_bridge.py",
))
ADDED = {GW + name for name in ("role_profiles.py", "voice_engine.py", "voice_input.py", "voice_policy.py", "realtime_models.py")}
RENDER_ADDED = {RENDER + name for name in ("render_profiles.py", "render_assets.py")}
MEDIA_ADDED = {GW + name for name in ("media_session.py", "livetalking_media.py")}
OVERLAY |= MEDIA_ADDED
ADDED |= MEDIA_ADDED | RENDER_ADDED | {GW + "rtc_transport.py", GW + "rtc_transport.js", GW + "render_backend.py", GW + "peizong_search.py"}
OVERLAY |= RENDER_ADDED | {RENDER + name for name in ("engine50.py", "render50.py", "lip_stability.py")}
PINNED = {RENDER + name for name in ("encoder50.py", "motion_transitions.py", "idle_scheduler.py")}


def digest(body):
    return sha256(body).hexdigest()


def manifest(files):
    return "".join(f"{digest(body)}  {name}\n" for name, body in sorted(files.items())).encode()


def load_baseline(path):
    # Restrict the inputs before opening a zip or following any manifest paths.
    if path.is_symlink() or path.stat().st_size > 2_000_000 or digest(path.read_bytes()) != BASELINE_SHA:
        raise ValueError("Expected the pinned D source archive")
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        expected = set(runtime_layout.peizong_d_sources()) - ADDED | PINNED | {"SHA256SUMS"}
        if len(archive.namelist()) != len(names) or names != expected:
            raise ValueError("Unexpected D source layout")
        files = {name: archive.read(name) for name in names - {"SHA256SUMS"}}
        sums = archive.read("SHA256SUMS")
        if digest(sums)[:12] != BASELINE_ID or manifest(files) != sums:
            raise ValueError("Wrong D manifest")
        return files


def overlay(baseline, project=PROJECT):
    files = dict(baseline)
    source_map = runtime_layout.peizong_d_sources()
    for name, relative in source_map.items():
        if name in PINNED:
            continue
        src = project / relative
        if src.is_symlink() or not src.resolve().is_relative_to(project.resolve()):
            raise ValueError("Unexpected source link " + name)
        body = src.read_bytes().replace(b"\r\n", b"\n")
        if name not in OVERLAY:
            if body != files[name].replace(b"\r\n", b"\n"):
                raise ValueError("Unexpected non-voice change " + name)
            continue
        if name.endswith(".py"):
            compile(body, name, "exec")
        files[name] = body
    if set(files) != set(source_map) | PINNED or not (OVERLAY <= set(files)):
        raise ValueError("Incomplete trial package")
    return files


def build(baseline_path, output):
    files = overlay(load_baseline(baseline_path))
    sums = manifest(files)
    # Stable timestamps make repeated builds comparable. The deployment
    # environment, accounts, conversations, logs and credentials are excluded.
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, body in sorted({**files, "SHA256SUMS": sums}.items()):
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o100644 << 16
            archive.writestr(info, body, compress_type=zipfile.ZIP_DEFLATED)
    return digest(sums)[:12], len(files), digest(output.read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="Pinned D source zip")
    parser.add_argument("output", type=Path, help="New local candidate zip")
    arguments = parser.parse_args()
    print("TRIAL", *build(arguments.baseline, arguments.output))
