"""Checks for the single-display release. Only the host can change the public route."""
from contextlib import closing
import hashlib
import http.client
from pathlib import Path
import re
import sqlite3
import shutil
import ssl
import time

import release_guard as guard


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint(record, package=None):
    package = package or Path(__file__).resolve().parent
    release = Path(record["release"])
    manifest = package / "SHA256SUMS"
    guard.require(digest(manifest) == record["package_sha"], "Changed deployment package")
    for line in manifest.read_text().splitlines():
        expected, name = line.split("  ", 1)
        guard.require(digest(package / name) == expected, "Changed package file " + name)
        if name.startswith("multi_avatar_pkg/"):
            relative = name.split("/", 1)[1]
            root = release / "avatar-2d"
            target = (root if relative.startswith("service/") else root / "experiments") / relative
        elif name == "validate_multi_avatar_release.py":
            target = release / name
        else:
            continue
        guard.require(digest(target) == expected, "Changed installed file " + name)
    cfg = guard.read(release / "state/settings.json")
    guard.require(cfg.get("model") == "qwen-audio-3.1-realtime-flash"
                  and cfg.get("avatar_id") == "xiaolin" and cfg.get("dialogue_mode") == "qwen_realtime"
                  and cfg.get("knowledge_enabled") is True and cfg.get("memory_enabled") is False
                  and cfg.get("mcp_enabled") is False, "Unexpected kiosk settings")
    paths = ["state/settings.json", "state/avatar_wake_words.json", "candidate.json"]
    paths += [str(p.relative_to(release)) for p in (release / "state/personas").glob("*.json")]
    return {name: digest(release / name) for name in paths}


def verify_seal(record):
    release = Path(record["release"])
    guard.require(guard.read(release / "validated-state.json") == fingerprint(record),
                  "Candidate changed after validation")


def idle(h):
    guard.require(h.get("status") == "ready" and h.get("rtc_state") in ("absent", "closed")
                  and not any(h.get(k) for k in ("rtc_connected", "session_present", "wake_listening",
                                                "voice_awake", "provider_connected", "render_error"))
                  and h.get("audio_queue") == 0 and (h.get("log_writer") or {}).get("pending") == 0,
                  "Display connected, listening, unhealthy or still writing logs")


def prior_idle(h, record):
    if h.get("log_writer") is None:
        # The original gateway writes synchronously and has no WebSocket owner metric.
        filename = Path(record["previous_release"]) / "avatar-2d/experiments/qwen-realtime-v2/gateway50.py"
        code = filename.read_text(encoding="utf8")
        guard.require("DialogueLogger(" in code and "DialogueWriter(" not in code
                      and "asyncio.to_thread(self.dlog" not in code, "Unknown log writer")
        port = f':{record["previous_port"]:04X}'
        sockets = [line.split()[3] for line in Path("/proc/net/tcp").read_text().splitlines()[1:]
                   if line.split()[1].endswith(port)]
        guard.require("0A" in sockets and set(sockets) <= {"0A", "06"}, "Existing gateway connection")
        h = dict(h, log_writer={"pending":0})
    idle(h)


def log_root(release, role):
    state = release / "state"
    guard.require(state.is_dir() and not state.is_symlink(), "Unsafe log state")
    if role is None:
        return state
    guard.require(isinstance(role, str) and re.fullmatch("[a-z][a-z0-9_-]{0,63}", role),
                  "Invalid log role")
    return state / "role-logs" / ("role-" + role)


def validate_log_paths(release, root):
    base = (release / "state").resolve()
    guard.require(root.resolve() == base / root.relative_to(release / "state"),
                  "Unexpected log directory alias")
    for path in (root / "logs", root / "dialogue_logs.sqlite3",
                 root / "dialogue_logs.sqlite3-wal", root / "dialogue_logs.sqlite3-shm"):
        guard.require(not path.is_symlink() and path.resolve() == root.resolve() / path.name
                      and (not path.is_file() or path.stat().st_nlink == 1), "Unexpected log alias")
    for path in (root / "logs").glob("dialogue-????-??-??.jsonl"):
        guard.require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1,
                      "Unexpected daily log alias")


def sync_logs(source, target, role=None):
    # The selected role comes from the sealed candidate, in both directions.
    # Unclassified historical data never becomes that role's working database.
    def scoped(release):
        path = release / "state/role-logs"
        guard.require(not path.is_symlink() and (not path.exists() or path.is_dir()),
                      "Unexpected role log root")
        return path.is_dir()
    source_scoped, target_scoped = scoped(source), scoped(target)
    if source_scoped or target_scoped:
        guard.require(role is not None, "Missing role for log transfer")
    src_root = log_root(source, role if source_scoped else None)
    dst_root = log_root(target, role if source_scoped or target_scoped else None)
    validate_log_paths(source, src_root)
    validate_log_paths(target, dst_root)
    src = src_root / "dialogue_logs.sqlite3"
    dst = dst_root / "dialogue_logs.sqlite3"
    guard.require(src.is_file() and not dst.is_symlink() and src.resolve() != dst.resolve(),
                  "Unsafe dialogue database path")
    if target_scoped and not source_scoped:
        # Legacy first cutover. The prior release is retained intact.
        guard.require(dst.is_file(), "Missing role database on candidate")
        return
    dst_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(src.as_uri()+"?mode=ro", uri=True)) as a, \
         closing(sqlite3.connect(dst)) as b:
        if dst.stat().st_size:
            backup = target / ("before-sync-" + str(time.time_ns()) + ".sqlite3")
            with closing(sqlite3.connect(backup)) as saved:
                b.backup(saved)
        a.backup(b)
        guard.require(b.execute("PRAGMA quick_check").fetchall() == [("ok",)], "Bad dialogue DB")
        def signature(db):
            h = hashlib.sha256()
            for line in db.iterdump():
                h.update(line.encode("utf8") + b"\n")
            return h.digest()
        guard.require(signature(a) == signature(b), "Dialogue data changed during sync")

    logs = dst_root / "logs"
    daily = "dialogue-????-??-??.jsonl"
    saved = target / ("before-logs-" + str(time.time_ns()))
    logs.mkdir(exist_ok=True)
    saved.mkdir(mode=0o700)
    for path in logs.glob(daily):
        path.rename(saved / path.name)
    for path in (src_root / "logs").glob(daily):
        guard.require(not path.is_symlink(), "Unexpected log symlink")
        shutil.copy2(path, logs / path.name)
        guard.require(digest(path) == digest(logs / path.name), "Log archive drift")


RULE = ('if ($uri !~ "^/(?:admin|demo[.]js|ws|api/(?:health|poster|weather|settings|'
        'rtc-config|avatars|offer|capabilities|logs(?:/export)?|knowledge(?:/[a-zA-Z0-9_-]+)?|'
        'admin/(?:search|release)))?$") { return 403; }')


def route(text, drain=False):
    pattern = r"(?m)^([ \t]*)listen\s+6444\s+ssl;"
    guard.require(len(re.findall(pattern, text)) == 1, "Unexpected HTTPS listener")
    if not drain and RULE in text:
        return text
    rule = 'if ($uri != /api/health) { return 503; }' if drain else RULE
    return re.sub(pattern, lambda m: m[0] + "\n" + m[1] + rule, text)


def wait_http(path, status):
    for _ in range(30):
        conn = http.client.HTTPSConnection("127.0.0.1", 6444, timeout=3,
                                           context=ssl._create_unverified_context())
        try:
            conn.request("GET", path, headers={"Connection":"close"})
            if conn.getresponse().status == status:
                return
        finally:
            conn.close()
        time.sleep(.2)
    raise RuntimeError("Entry policy verification failed")


def drain(original, record, reload_nginx, reverse=False):
    old, new = Path(record["previous_release"]), Path(record["release"])
    def check():
        prior = guard.health(record["previous_port"])
        prior_idle(prior, record)
        idle(guard.health(record["port"]))
        guard.require(prior.get("settings", {}).get("revision") == record["previous_revision"]
                      and digest(old / "state/settings.json") == record["source_settings_sha"],
                      "Previous settings changed")
    check()
    guard.NGINX.write_text(route(original, True))
    reload_nginx()
    wait_http("/api/avatars", 503)
    # Sample twice so an in-flight upgrade or a pending DB write can finish.
    check()
    time.sleep(1)
    check()
    role = guard.read(new / "state/settings.json")["avatar_id"]
    sync_logs(new, old, role) if reverse else sync_logs(old, new, role)
    check()
