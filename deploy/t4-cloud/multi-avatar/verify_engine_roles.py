"""Check the accepted D Git snapshot and compare public role behavior offline.

Run from the gateway Python environment. No network, live settings or databases.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
GATEWAY = Path("avatar-2d/experiments/qwen-realtime-v2")
REVISION = "0364adabed02e516537a61cfe2b211c086553c75"
SNAPSHOT = ROOT / "docs/avatar-engine-d.sha256"
MODULES = ("capabilities.py", "provider.py", "wake_gate.py", "human_turn_helpers.py")
PROBE = """
import json
import capabilities as c
from provider import voice_for
try:
    from role_profiles import fay_profile
except ModuleNotFoundError:
    fay_profile = c.avatar_profile

data = {}
for aid in c.AVATARS:
    data['fay/' + aid] = fay_profile(aid)
for model in c.MODELS:
    data[model] = c.public_avatar_catalog(model)
    for aid in c.AVATARS:
        cfg = dict(c.DEFAULT, avatar_id=aid, model=model)
        for flag in (True, False):
            available = dict(knowledge=flag, memory=flag)
            data[f'{aid}/{model}/{flag}'] = [
                voice_for(aid, model),
                c.instruction(cfg, env_context='fixed', available=available),
                c.coordinator_tool_for(aid, available),
            ]
print(json.dumps(data, sort_keys=True))
"""


def snapshot():
    files = {}
    for line in SNAPSHOT.read_text(encoding="utf-8").splitlines():
        expected, path = line.split("  ", 1)
        if path in files or not path.startswith(("avatar-2d/", "deploy/")) or ".." in path.split("/"):
            raise ValueError("Invalid baseline path")
        code = subprocess.check_output(
            ["git", "cat-file", "blob", REVISION + ":" + path], cwd=ROOT
        ).replace(b"\r\n", b"\n")
        if hashlib.sha256(code).hexdigest() != expected:
            raise ValueError("Baseline mismatch " + path)
        files[path] = code
    if len(files) != 40:
        raise ValueError("Incomplete D snapshot")
    return files


def probe(directory):
    env = dict(os.environ, PYTHONUTF8="1")
    for key in ("PEIZONG_PREVIEW", "XIAOLIN_ONLY", "XIAOLIN_KIOSK", "PYTHONPATH"):
        env.pop(key, None)
    return json.loads(subprocess.check_output(
        [sys.executable, "-B", "-c", PROBE], cwd=directory, env=env, timeout=30
    ))


def verify():
    files = snapshot()
    with tempfile.TemporaryDirectory() as mirror:
        for name in MODULES:
            (Path(mirror) / name).write_bytes(files[(GATEWAY / name).as_posix()])
        before = probe(mirror)
    after = probe(ROOT / GATEWAY)
    changed = [k for k in sorted(before.keys() | after.keys()) if before.get(k) != after.get(k)]
    if changed or len(before) != 17:
        raise ValueError("Role behavior changed in " + ", ".join(changed))
    print("Verified", len(files), "baseline files and", len(before), "catalog/voice/prompt/tool cases")


if __name__ == "__main__":
    verify()
