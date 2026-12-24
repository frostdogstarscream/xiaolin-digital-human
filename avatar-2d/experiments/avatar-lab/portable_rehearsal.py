"""Run the browser rehearsal against the exact offline kit, never the user's studio."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
import urllib.request
import zipfile

ADDRESS = re.compile(r"(http://127\.0\.0\.1:[0-9]{1,5})/#([A-Za-z0-9_-]{43})")


class Portable:
    """Only the disposable child uses the private browser handoff."""
    def __init__(self, exe, state):
        self.exe, self.state = exe, state
        self.host = self
        self.proc = None

    async def start(self):
        command = shlex.join([Path(sys.executable).as_posix(), "-I", "-S",
                              Path(__file__).resolve().as_posix(), "--handoff", "%s"])
        if os.pathsep in command or command.count("%s") != 1:
            raise RuntimeError("Unsupported interpreter path")
        system = Path(os.environ["SystemRoot"])
        env = dict(os.environ, BROWSER=command,
                   PATH=os.pathsep.join(map(str, [system / "System32", system])))
        self.proc = await asyncio.create_subprocess_exec(
            self.exe, "--state", self.state, cwd=self.state.parent, env=env,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        async with asyncio.timeout(18):
            while line := await self.proc.stdout.readline():
                match = ADDRESS.fullmatch(line.decode("ascii", errors="ignore").strip())
                if match:
                    self.origin, self.proof = match.groups()
                    return match.group()
        raise RuntimeError("No private browser handoff")

    def request(self, method):
        request = urllib.request.Request(
            self.origin + "/api/" + method, data=b"{}",
            headers={"Origin": self.origin, "Content-Type":"application/json", "X-Studio": self.proof})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=6) as result:
            return json.load(result)

    def views(self):
        return self.request("snapshot")["roles"]

    async def verify_exit(self):
        if await asyncio.wait_for(self.proc.wait(), timeout=9):
            raise RuntimeError("Unclean exit")

    async def close(self):
        if not self.proc:
            return
        try:
            if self.proc.returncode is None:
                if hasattr(self, "proof"):
                    await asyncio.to_thread(self.request, "exit")
            await self.verify_exit()
        finally:
            if self.proc.returncode is None:
                self.proc.terminate()
                await self.proc.wait()


def ready(archive, expected, root):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise ValueError("Kit digest does not match trusted build")
    with zipfile.ZipFile(archive) as z:
        if z.testzip() or len(set(z.namelist())) != len(z.namelist()):
            raise ValueError("Bad ZIP")
        for member in z.namelist():
            path = root / member
            if not path.resolve().is_relative_to(root) or path.drive != root.drive or ":" in member:
                raise ValueError("Bad package path")
        z.extractall(root)
    [exe] = root.rglob("AvatarStudio.exe")
    manifest = exe.parent / "SHA256.json"
    files = {p.relative_to(exe.parent).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in root.rglob("*") if p.is_file() and p != manifest}
    if json.loads(manifest.read_text(encoding="utf8")) != files:
        raise ValueError("Extracted files changed")
    print("Checked", len(files), "files")
    return exe


if __name__ == "__main__":
    if sys.argv[1:2] == ["--handoff"]:
        # Parent redirects this helper's stdout into a private anonymous pipe.
        if len(sys.argv) == 3 and ADDRESS.fullmatch(sys.argv[2]) and not sys.stdout.isatty():
            print(sys.argv[2], flush=True)
        sys.exit(0)
    if not __debug__ or os.name != "nt" or len(sys.argv) != 4:
        raise SystemExit("portable_rehearsal.py <shots> <zip> <trusted sha256>")
    from browser_rehearsal import run_all
    with tempfile.TemporaryDirectory(prefix="离线试用 ") as folder:
        binary = ready(Path(sys.argv[2]), sys.argv[3], Path(folder).resolve())
        asyncio.run(run_all(lambda state: Portable(binary, state)))
