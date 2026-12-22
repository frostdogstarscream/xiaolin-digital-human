"""Host-side checks shared by the multi-avatar release commands (Linux, stdlib only)."""
import argparse
import contextlib
import http.client
import json
import os
import re
import ssl
import subprocess
import tempfile
import time
from pathlib import Path

BASE = Path("/opt/xiaolin")
DEPLOY = BASE / "deployment"
NGINX = BASE / "releases/20261110-ports/deployment/nginx.conf"
RUNTIME = DEPLOY / "current-runtime.json"
CONTROL = DEPLOY / "control-current.sh"
RECORD = DEPLOY / "multi-avatar-release.json"
PORTS = {8775, 8776, 8777}
PREFIX = "xiaolin-formal50-multi-avatar"
UPSTREAM = re.compile(r"(?m)^[ \t]*proxy_pass[ \t]+http://127\.0\.0\.1:(877[567])[ \t]*;")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, text):
    """Atomic metadata update. Preserve executable bits on control-current.sh."""
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        tmp.write(text.encode("utf-8"))
    try:
        temp.chmod(mode)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def save(path, data):
    write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


@contextlib.contextmanager
def locked():
    import fcntl
    with (DEPLOY / ".multi-avatar.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def docker(*args, timeout=100):
    # Do not expose inherited environment variables in CalledProcessError.
    try:
        result = subprocess.run(["docker", *args], stdout=subprocess.PIPE, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Docker timeout: " + args[0]) from None
    require(result.returncode == 0, "Docker failed: " + args[0])
    return result.stdout.strip()


def upstream(text):
    matches = list(UPSTREAM.finditer(text))
    require(len(matches) == 1, "Expected one formal upstream")
    return matches[0]


def inspect_role(name, release, port, expected_id=None):
    require(re.fullmatch(r"xiaolin-formal50-(?:dit-v2-fay|multi-avatar(?:-[a-f0-9]{12})?)", name),
            "Unexpected formal container")
    require(release.parent == BASE / "releases" and release.name.startswith("formal50-")
            and release.is_dir() and not release.is_symlink(), "Invalid formal directory")
    info = json.loads(docker("inspect", "--type=container", name))[0]
    cid = info["Id"]
    require(re.fullmatch("[a-f0-9]{64}", cid) and info["Name"] == "/" + name
            and (expected_id is None or cid == expected_id), "Container identity changed")
    require(info["State"]["Running"] and not info["State"].get("Restarting"), "Container not running")
    mounts = [m["Source"] for m in info["Mounts"] if m["Destination"] == "/formal"]
    env = info["Config"]["Env"]
    require(mounts == [str(release)] and f"QWEN_DEMO_PORT={port}" in env, "Mount or port mismatch")
    return info


def active():
    runtime = read(RUNTIME)
    port = int(upstream(NGINX.read_text()).group(1))
    info = inspect_role(runtime["formal_container"], Path(runtime["formal_release"]), port)
    return runtime, port, info


def port_pair(record):
    pair = (record["previous_port"], record["port"])
    return pair in ((8775,8776),(8776,8775),(8777,8775)) or (
        pair in ((8775,8777),(8776,8777)) and record.get("xiaolin_only") is True
        and bool(re.fullmatch("[a-f0-9]{64}",record.get("draining_id","")))
        and record["draining_id"] != record["previous_id"])


def check(record):
    runtime, port, info = active()
    require(bool(record["formal_gpu"]) and record["previous_id"] == info["Id"], "Invalid release source")
    key = record["release_id"]
    require(re.fullmatch("[a-f0-9]{12}", key)
            and record["container"] == PREFIX + "-" + key
            and record["release"] == str(BASE / "releases" / ("formal50-multi-avatar-" + key))
            and not Path(record["release"]).is_symlink(), "Invalid candidate")
    require(record["previous_container"] == runtime["formal_container"]
            and record["previous_release"] == runtime["formal_release"]
            and record["previous_port"] == port,
            "Active release changed since staging")
    require(record["container"] != runtime["formal_container"]
            and record["release"] != runtime["formal_release"]
            and port_pair(record), "Candidate overlaps active release")
    return info


def selected():
    parser = argparse.ArgumentParser()
    parser.add_argument("release_id", help="ID printed by stage_multi_avatar_release.py")
    args = parser.parse_args()
    record = read(RECORD)
    require(record["release_id"] == args.release_id, "A different release has been staged")
    return record


def health(port):
    # Only loopback connections; no proxy, redirection or external request.
    if port == 6444:
        # The local Nginx certificate is issued for the public endpoint.
        conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=3,
                                           context=ssl._create_unverified_context())
    else:
        require(port in PORTS, "Unexpected health port")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", "/api/health", headers={"Connection": "close"})
        response = conn.getresponse()
        if response.status != 200:
            raise OSError(f"Health HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def wait_ready(port, release_id, seconds, record):
    single = record.get("xiaolin_only",False)
    expected = {"xiaolin"} if single else {"xiaolin","peizong"}
    deadline = time.monotonic() + seconds
    while True:
        try:
            h = health(port)
            if (h.get("status") == "ready" and h.get("release_id") == release_id
                    and set(h.get("avatars", ())) == expected
                    and (not single or (h.get("avatar_id") == "xiaolin"
                         and h.get("settings",{}).get("vad_silence_ms")==record["vad_ms"]
                         and h.get("dialogue_mode")=="qwen_realtime"))
                    and h.get("video_fps") == 50 and not h.get("render_error")):
                return
        except (OSError, http.client.HTTPException, ValueError):
            pass
        require(time.monotonic() < deadline, f"Release health timeout on {port}")
        time.sleep(1)


def candidate(record):
    previous = check(record)
    require(record["candidate_id"] and record["candidate_id"] != previous["Id"], "Invalid candidate ID")
    info = inspect_role(record["container"], Path(record["release"]), record["port"], record["candidate_id"])
    require(info["State"]["StartedAt"] == record["started_at"], "Candidate restarted")
    require("MULTI_AVATAR_RELEASE_ID=" + record["release_id"] in info["Config"]["Env"],
            "Candidate release ID mismatch")


def verify_report(record):
    if record.get("kiosk"):
        switched = read(Path(record["release"]) / "switch-validation.json")
        require(switched.get("release_id")==record["release_id"] and switched.get("passed")
                and switched.get("returned")=="qwen-audio-3.1-realtime-flash","Provider switch not validated")
        normal = read(Path(record["release"]) / "normal-validation.json")
        require(normal.get("release_id") == record["release_id"] and normal.get("kiosk")
                and normal.get("turns", 0) >= 2 and normal.get("m31") and normal.get("access")
                and normal.get("wake") and normal.get("interrupt")
                and normal.get("model") == "qwen-audio-3.1-realtime-flash", "Kiosk checks missing")
    report = read(Path(record["release"]) / "validation-multi-avatar.json")
    if record.get("xiaolin_only"):
        mode_ok = (report.get("video_codec")=="H264" and report.get("avatars_verified") == ["xiaolin"] and report.get("peizong_blocked") is True
                   and report.get("audio",{}).get("voiced",0)>0 and len(report.get("samples",[]))>=3
                   and report.get("vad_ms")==record["vad_ms"])
    else:
        mode_ok = report.get("zero_drop_rtc_preserved") is True
    require(mode_ok and report.get("status") == "PASSED" and report.get("release_id") == record["release_id"]
            and report.get("port") == record["port"] and report.get("received_fps", 0) >= 46.5
            and report.get("dimensions") == [[1080, 1920]]
            and report.get("returned_to_xiaolin") is True, "No matching successful validation")


def validate(record):
    candidate(record)
    release = Path(record["release"])
    proof = release / "verified.json"
    proof.unlink(missing_ok=True)
    (release / "validation-multi-avatar.json").unlink(missing_ok=True)
    wait_ready(record["port"], record["release_id"], 5, record)
    if record.get("kiosk"):
        import release_safety as safety
        require(not (release / "activated.json").exists(), "Already activated")
        (release / "normal-validation.json").unlink(missing_ok=True)
        safety.fingerprint(record)
        (release / "switch-validation.json").unlink(missing_ok=True)
    marker = release / ".validating"
    if record.get("xiaolin_only"):
        marker.touch(exist_ok=False)
    try:
        if record.get("kiosk"):
            docker("exec", record["candidate_id"], "python", "-u", "/formal/validate_multi_avatar_release.py",
                   "--switch", timeout=150)
            time.sleep(2)
            candidate(record)
            before = safety.fingerprint(record)
        docker("exec", record["candidate_id"], "python", "-u", "/formal/validate_multi_avatar_release.py",
               timeout=360)
    finally:
        if record.get("xiaolin_only"):
            marker.unlink(missing_ok=True)
    candidate(record)
    verify_report(record)
    if record.get("kiosk"):
        require(before == safety.fingerprint(record), "Candidate changed during validation")
        save(release / "validated-state.json", before)
    save(proof, record)
    print("VERIFIED", record["release_id"])


if __name__ == "__main__":
    with locked():
        validate(selected())
