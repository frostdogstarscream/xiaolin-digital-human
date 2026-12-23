"""One-shot SSH read using the project's pinned host key and an interactive password."""
import base64
import getpass
import hashlib
import json
import paramiko
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
DEST = ROOT/"output"/"knowledge-m2-local"
PIN = "SHA256:osgVW3L3qQHK12d4uNtYayKuBQ4rRtsA0t48wB79EHM"
REMOTE = """import sqlite3, json, pathlib, sys, hashlib
base = pathlib.Path('/opt/xiaolin/evaluations/presenter-v2-1080/avatar-2d/runtime/qwen-realtime-v2')
payload = {}
for role, filename in [('xiaolin','capabilities.sqlite3'),('peizong','capabilities_peizong.sqlite3')]:
    p = (base/filename).resolve(strict=True)
    wal = pathlib.Path(str(p)+'-wal')
    shm = pathlib.Path(str(p)+'-shm')
    def signature():
        return [(s.st_ino,s.st_size,s.st_mtime_ns) if s else None for s in
                (p.stat(),wal.stat() if wal.exists() else None)]
    before = signature()
    live = wal.exists() and wal.stat().st_size > 0
    if live and not shm.exists():
        raise RuntimeError('WAL has no existing shared index; refusing to create files')
    db = sqlite3.connect(p.as_uri()+'?mode=ro'+('' if live else '&immutable=1'),uri=True,timeout=1)
    try:
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA temp_store=MEMORY')
        db.execute('BEGIN')
        db.row_factory = sqlite3.Row
        rows = [dict(r) for r in db.execute(
            "SELECT id,user,title,content,model,vector,created FROM documents WHERE kind='knowledge' ORDER BY id")]
        payload[role] = rows
    finally:
        db.close()
    if not live and signature()!=before:
        raise RuntimeError('Database changed during immutable read')
data = json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()
sys.stdout.buffer.write(hashlib.sha256(data).hexdigest().encode()+b'\\n'+data)
"""


def main():
    target = DEST/"knowledge94.json"
    if target.exists():
        raise FileExistsError("Existing snapshot retained")
    key = paramiko.HostKeys(str(ROOT/"runtime/server-4t4/known_hosts"))["192.0.2.94"]["ssh-ed25519"]
    if "SHA256:"+base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=") != PIN:
        raise RuntimeError("Unexpected host key")
    print("94 业务知识只读迁移 | 请输入 SSH 密码（无回显）",flush=True)
    if not sys.stdin.isatty():
        raise RuntimeError("Terminal required")
    with paramiko.SSHClient() as client:
        client.get_host_keys().add("[192.0.2.94]:6025","ssh-ed25519",key)
        client.connect("192.0.2.94",port=6025,username="root",password=getpass.getpass("SSH password: "),
                       allow_agent=False,look_for_keys=False,timeout=12,auth_timeout=20)
        stdin,stdout,stderr = client.exec_command("python3 -I -B -",timeout=30)
        stdin.write(REMOTE)
        stdin.flush()
        stdin.channel.shutdown_write()
        output = stdout.read()
        if stdout.channel.recv_exit_status():
            error = stderr.read()
            reason = next((s for s in ("SyntaxError","FileNotFoundError","OperationalError","RuntimeError")
                           if s.encode() in error),"read error")
            (DEST/"ssh-reason.txt").write_text(reason)
            raise RuntimeError(reason)
    checksum, _, data = output.partition(b"\n")
    if hashlib.sha256(data).hexdigest().encode() != checksum:
        raise ValueError("Invalid snapshot")
    payload = json.loads(data)
    if set(payload) != {"xiaolin","peizong"}:
        raise ValueError("Invalid avatar list")
    with target.open("xb") as f:
        f.write(data)
    print("业务知识读取完成，SSH 已退出。", {k:len(v) for k,v in payload.items()})


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("只读读取未完成",type(error).__name__)
        (DEST/"ssh-status.txt").write_text(type(error).__name__)
        input("按回车关闭")
        sys.exit(1)
