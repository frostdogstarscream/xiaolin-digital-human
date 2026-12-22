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
        if mount["Destination"] != "/formal":
            args += ["-v", mount["Source"] + ":" + mount["Destination"] + ("" if mount["RW"] else ":ro")]

    args += [
        "-v", str(release) + ":/formal",
        "-w", "/formal/avatar-2d",
        info["Image"],
        "python", "/formal/avatar-2d/experiments/qwen-realtime-v2/gateway50.py",
    ]

    cid = guard.docker(*args)
    guard.wait_ready(record["port"], record["release_id"], 180)
    candidate = guard.inspect_role(record["container"], release, record["port"], cid)
    guard.require(cid != info["Id"], "Docker returned the active ID")
    guard.check(record)
    record.update(candidate_id=cid, started_at=candidate["State"]["StartedAt"])
    guard.save(guard.RECORD, record)
    print("CANDIDATE_READY", record["container"], record["port"])


if __name__ == "__main__":
    with guard.locked():
        start(guard.selected())
