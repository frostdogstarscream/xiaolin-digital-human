"""Start a fresh candidate. An occupied name or port is an error, never a cleanup request."""
import socket
from pathlib import Path

import release_guard as guard


def start(record):
    info = guard.check(record)
    release = Path(record["release"])
    guard.require(guard.read(release / "candidate.json") == record, "Staging metadata mismatch")
    for path in ("material-cache/complete.json", "material-cache-peizong/complete.json",
                 "dit-v2-assets/xiaolin_dit_student256_full_best.pth",
                 "dit-v2-assets-peizong/peizong_v2_dit_student256_v5_best.pth",
                 "validate_multi_avatar_release.py"):
        if record.get("xiaolin_only") and "peizong" in path:
            continue
        guard.require((release / path).is_file(), f"Missing {path}")
    with socket.socket() as port_probe:
        port_probe.bind(("127.0.0.1", record["port"]))

    args = [
        "run", "-d",
        "--name", record["container"],
        "--restart", "no",
        "--network", "host",
        "--device", "nvidia.com/gpu=" + record["formal_gpu"],
        "--shm-size", "2g",
    ]
    overridden = (
        "XIAOLIN_KIOSK=", "XIAOLIN_ONLY=", "XIAOLIN_SEED_VERIFIED=", "XIAOLIN_SEED_KEY=",
        "MULTI_AVATAR_RELEASE_ID=",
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
        "XIAOLIN_ONLY=" + ("1" if record.get("xiaolin_only") else "0"),
        f"MULTI_AVATAR_RELEASE_ID={record['release_id']}",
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
        if mount["Destination"] not in ("/formal","/run/secrets/seeduplex.key","/run/xiaolin-m31","/run/secrets/xiaolin-admin.key"):
            args += ["-v", mount["Source"] + ":" + mount["Destination"] + ("" if mount["RW"] else ":ro")]

    if record.get('kiosk'):
        admin=guard.DEPLOY/'secrets/xiaolin-admin.key'
        ipc=guard.BASE/'shared/xiaolin-m31/ipc'
        guard.require(admin.is_file() and not admin.is_symlink() and not admin.stat().st_mode & 0o077
                      and (ipc/'knowledge.sock').is_socket(),'Missing M3.1 or admin credential')
        args+=['-e','XIAOLIN_KIOSK=1','-v',str(admin)+':/run/secrets/xiaolin-admin.key:ro',
               '-v',str(ipc)+':/run/xiaolin-m31:ro']
    key = guard.DEPLOY / "secrets/seeduplex.key"
    if record.get("xiaolin_only") and key.is_file():
        guard.require(not key.is_symlink() and key.stat().st_mode & 0o077 == 0,
                      "Unsafe Seeduplex key permissions")
        args += ["-v", str(key)+":/run/secrets/seeduplex.key:ro"]
        # Verification is tied to this key and never inherited from another release.
        verified = key.with_suffix(".verified")
        if verified.is_file():
            import hashlib
            if verified.read_text().strip() == hashlib.sha256(key.read_bytes()).hexdigest():
                args += ["-e","XIAOLIN_SEED_VERIFIED=1"]
    args += [
        "-v", str(release) + ":/formal",
        "-w", "/formal/avatar-2d",
        info["Image"],
        "python", "/formal/avatar-2d/experiments/qwen-realtime-v2/gateway50.py",
    ]

    cid = guard.docker(*args)
    guard.wait_ready(record["port"], record["release_id"], 180, record)
    candidate = guard.inspect_role(record["container"], release, record["port"], cid)
    guard.require(cid != info["Id"], "Docker returned the active ID")
    guard.check(record)
    record.update(candidate_id=cid, started_at=candidate["State"]["StartedAt"])
    guard.save(guard.RECORD, record)
    print("CANDIDATE_READY", record["container"], record["port"])


if __name__ == "__main__":
    with guard.locked():
        start(guard.selected())
