"""Build a source-only deployment payload from this checkout, without SSH or Docker."""
import argparse
import hashlib
import json
from pathlib import Path

import runtime_layout

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
SCRIPTS = (
    "runtime_layout.py", "release_safety.py", "rollback_xiaolin.py", "stage_multi_avatar_release.py", "start_multi_avatar_candidate.py", "release_guard.py",
    "validate_multi_avatar_release.py", "activate_multi_avatar_release.py",
    "ingest_peizong_kb.py", "demo_role_a_studio_kb_20260901.json",
)


def legacy_files(xiaolin_only):
    files = {name: HERE / name for name in SCRIPTS}
    if xiaolin_only:
        del files["ingest_peizong_kb.py"], files["demo_role_a_studio_kb_20260901.json"]
    else:
        files["peizong_qa.psv"] = HERE / "peizong_qa.psv"
    for name, source in runtime_layout.sources(peizong=not xiaolin_only).items():
        files[runtime_layout.PACKAGE + name] = PROJECT / source
    return files


def build(target, xiaolin_only=False, *, peizong_d=False):
    if xiaolin_only and peizong_d:
        raise ValueError("Choose only one avatar profile")
    if peizong_d:
        # Source-only, no activation, seed databases, settings or previous release.
        files = {name: PROJECT / source for name, source in runtime_layout.peizong_d_sources().items()}
    else:
        files = legacy_files(xiaolin_only)
    target.mkdir(parents=True, exist_ok=False)
    manifest = []
    for name, source in sorted(files.items()):
        if source.is_symlink() or not source.resolve().is_relative_to(PROJECT):
            raise ValueError("Unexpected source link " + name)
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
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--xiaolin-only", action="store_true")
    profile.add_argument("--peizong-d", action="store_true",
                         help="D kiosk sources and QA only, no dual-avatar deployment scripts")
    args = parser.parse_args()
    build(args.output, args.xiaolin_only, peizong_d=args.peizong_d)
