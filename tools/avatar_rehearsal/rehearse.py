"""Offline rehearsal for two specific commits. No ref update, build, or deploy."""
from argparse import ArgumentParser
from hashlib import sha256
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile

BASE = "ab0b4c7356340ceaead7749140530260f454397b"
CORE = "fffd1ee074ded2e9aee371dec8f34d61a1612cc0"
LAB = "a51a596959446afe8ee45ea11d9070f3a98b5d2d"
GATE = "avatar-2d/experiments/qwen-realtime-v2"
STUDIO = "avatar-2d/experiments/avatar-lab"
SOURCES = (GATE, "avatar-2d/source-manifest.json", "avatar-2d/experiments/presenter-50fps",
           "avatar-2d/experiments/presenter-v2-1080", "avatar-2d/service",
           "ai-knowledge/src", "deploy/t4-cloud/multi-avatar", "avatar-2d/tools")
SHARED = {"gateway50.py": 3, "rtc_transport.py": 1, "session_lifecycle.py": 4,
          "test_latency50.py": 0, "test_session_lifecycle.py": 0}


# Fingerprints of the reviewed integration in this rehearsal, never deployable inputs.
EXPECTED = {
    "gateway50.py": "af24967d70eb714129e76ac96b15455d761863af98095b2bf373fa854331220a",
    "rtc_transport.py": "0ab149c72f87873455567d0920b2b4fdb5821188300a13558f3962f68fb74b6c",
    "session_lifecycle.py": "333d5eb025b2eacb3df5522f0712ee4e34b03a8f6fb40160eeab1681c5c58ee0",
    "test_latency50.py": "7c765449e1d32f1f24d2fb7e53eed1fcb318ab3c667975420b4c86f135428c41",
    "test_session_lifecycle.py": "7b6d3d3a756d9acebd0fad053631988c4815e755ba88c0c38480e21d21f2c80c",
}


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True,
                          check=True, timeout=90).stdout


def changes(repo, head):
    names = git(repo, "diff", "--no-renames", "--name-only", "-z", BASE, head)
    return set(names.decode("utf-8").rstrip("\0").split("\0"))


def sources(repo, root, head, paths):
    # Read only regular code files and the two fictional studio fixtures.
    # Do not export deployment archives, role data, historical outputs or private settings.
    data = git(repo, "archive", "--format=tar", head, "--", *paths)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for item in tar:
            if not item.isfile():
                continue
            name = PurePosixPath(item.name)
            if name.is_absolute() or ".." in name.parts or "\\" in item.name or ":" in item.name:
                raise ValueError("Unexpected path")
            if (name.suffix not in (".py", ".cjs", ".js", ".html", ".css", ".svg")
                    and item.name not in ("avatar-2d/source-manifest.json", "docs/avatar-lab-pose.json",
                                           STUDIO + "/fixtures.json")):
                continue
            output = root / name
            output.parent.mkdir(exist_ok=True, parents=True)
            output.write_bytes(tar.extractfile(item).read())


def conflict_file(repo, name, expected, *, core=CORE, lab=LAB, recipe=None):
    # Use a separate, disposable location even for the three merge inputs.
    with tempfile.TemporaryDirectory() as path:
        for head in (core, BASE, lab):
            (Path(path) / head).write_bytes(git(repo, "show", head + ":" + GATE + "/" + name))
        p = subprocess.run(["git", "merge-file", "-p", "--diff3", core, BASE, lab],
                           cwd=path, capture_output=True, timeout=15)
    if p.returncode != expected:
        raise ValueError("Different merge result for " + name)
    matches = re.compile(r"^<<<<<<< .*?\n(.*?)^\|\|\|\|\|\|\| .*?\n(.*?)^=======\n(.*?)^>>>>>>> .*?\n",
                         re.MULTILINE | re.DOTALL)
    index = iter(range(expected))

    def resolve(match):
        left, base, right = match.groups()
        n = next(index)
        if recipe is not None:
            return recipe.resolve(name, n, left, base, right)
        if name == "gateway50.py":
            if n == 0:
                return "from session_lifecycle import SessionLifetime, STANDBY_RELEASED, start_reader\n"
            if n == 1:
                # Keep the isolated-only Main gate and the checked pair of media tracks.
                return left.replace("self.pc,self.player,", "self.pc,tracks,")
            return right.replace('self.end_trace("interrupted")', 'self.end_trace(phase)')
        if name == "rtc_transport.py" and not base:
            return left + right
        if name != "session_lifecycle.py":
            raise ValueError("Unexpected conflict")
        if n == 0:
            return right.replace("await cancel_children", "pending = await cancel_children")
        if n == 1:
            return """            released = await self._step("media_release", lambda: self._release_media(s), 1)
        if code == STANDBY_RELEASED:
            if (not released or not self.media_released or not listened or pending or self.retiring or self.late
                    or not s.pc or not s.media or not self.media_stopped or s.gateway.owner is not s):
                code = 1000
"""
        if n == 2:
            return "    async def _release_media(self, s):\n"
        return right.replace('s.lifetime.counts["media_release_deferred"] += 1',
                             'self.counts["media_release_deferred"] += 1\n            return\n'
                             '        self.media_released = True')

    merged, count = matches.subn(resolve, p.stdout.decode("utf8"))
    if count != expected or "<<<<<<<" in merged:
        raise ValueError("Unresolved conflict")
    if recipe is not None:
        merged = recipe.adjust(name, merged)
        compile(merged, name, "exec")
        return merged.encode("utf8")
    if name == "gateway50.py":
        merged = merged.replace("or not self.pc or not self.player or self.lifetime.negotiating",
                                "or not self.pc or not self.media or self.lifetime.negotiating")
        marker = "        await self.close(code=STANDBY_RELEASED)"
        merged = merged.replace(marker, """        try:
            server_tracks(self.media)
        except (ValueError, AttributeError):
            return False
""" + marker)
    if name == "session_lifecycle.py":
        merged = merged.replace("self.media_released = False", "self.media_released = self.media_stopped = False")
        merged = merged.replace("if not await media.stop():",
                                "self.media_stopped = await media.stop() is True\n        if not self.media_stopped:")
        merged = merged.replace("if s.media and not s.media.release():", "if s.media and s.media.release() is not True:")
        marker = '            counts["background_timeouts"] += len(pending)'
        if merged.count(marker) != 1:
            raise ValueError("Pending tasks cannot be verified")
        merged = merged.replace(marker, marker + "\n        return pending\n    return ()")
    if name == "test_session_lifecycle.py":
        merged = merged.replace("s.player = gw.XiaolinPlayer(NS())", "s.player = live.XiaolinPlayer(NS())")
    compile(merged, name, "exec")
    return merged.encode("utf-8")


def prepare(repo, root, *, recipe=None):
    core, lab = (CORE, LAB) if recipe is None else (recipe.CORE, recipe.LAB)
    overlap, checks = ((SHARED, EXPECTED) if recipe is None else (recipe.SHARED, recipe.EXPECTED))
    extra = set() if recipe is None else recipe.NOTES

    if git(repo, "merge-base", core, lab).strip().decode() != BASE:
        raise ValueError("Unexpected merge base")
    changed, added = changes(repo, core), changes(repo, lab)
    if changed & added != {GATE + "/" + name for name in overlap} | extra:
        raise ValueError("Unexpected overlapping paths")
    sources(repo, root, core, SOURCES)
    sources(repo, root, lab, sorted(k for k in added - changed
                                   if not k.startswith("docs/") or k == "docs/avatar-lab-pose.json"))
    for name, count in overlap.items():
        data = conflict_file(repo, name, count, core=core, lab=lab, recipe=recipe)
        if sha256(data).hexdigest() != checks[name]:
            raise ValueError("Review required for " + name)
        (root / GATE / name).write_bytes(data)
        print(name, count, sha256(data).hexdigest(), flush=True)


def exercise(repo, project, workspace, *, recipe=None):
    with tempfile.TemporaryDirectory(dir=workspace) as temp:
        root = Path(temp)
        prepare(repo, root, recipe=recipe)
        gate, studio = root / GATE, root / STUDIO
        (gate / "test_receipt.py").write_bytes(Path(__file__).with_name("receipt_probe.py").read_bytes())
        counts = (424, 99, 42, 1)
        if recipe is not None:
            recipe.prepare_extra(gate)
            counts = recipe.COUNTS
        python = project / "avatar-2d/.venv/Scripts/python.exe"
        vendor = project / "avatar-2d/vendor/LiveTalking-c7269433a2b6ecebcd9342445d2ecc882c98b0da"
        if not (vendor / "server/webrtc.py").is_file():
            raise FileNotFoundError("Pinned local player unavailable")
        manifest = root / "avatar-2d/source-manifest.json"
        config = json.loads(manifest.read_bytes())
        config["source_directory"] = str(vendor)
        manifest.write_text(json.dumps(config), encoding="utf8")
        paths = [vendor, gate.parent / "presenter-50fps", gate.parent / "presenter-v2-1080"]
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", HF_HUB_OFFLINE="1",
                   TRANSFORMERS_OFFLINE="1", AVATAR_TEST_FAY_ROOT=str(project / "fay-ue4/runtime/fay-local/app"),
                   PYTHONPATH=os.pathsep.join(map(str, paths)))
        # Exclude the one module that requires the studio reference library.
        modules = sorted(p.stem for p in gate.glob("test_*.py") if p.name != "test_peizong_library.py")
        js = sorted(p.name for p in gate.glob("test*.js"))
        results = []
        for title, size, cwd, cmd in [
            ("gateway", counts[0], gate, [python, "-B", "-m", "unittest", *modules]),
            ("client", counts[1], gate, ["node", "--test", *js]),
            ("studio", counts[2], studio, [python, "-B", "-m", "unittest", "discover"]),
            ("studio-client", counts[3], studio, ["node", "--test", "test_portable_edge.cjs"]),
        ]:
            run = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, timeout=135)
            report = (run.stdout + run.stderr).decode("utf8", "replace")
            counts = [s for s in report.splitlines() if s.startswith((
                "Ran ", "OK", "# tests", "# pass", "# fail", "# skipped", "FAILED"))]
            print(title, run.returncode, " ".join(counts), flush=True)
            if run.returncode:
                for line in report.splitlines():
                    if line.startswith(("FAIL:", "ERROR:", "not ok ", "ModuleNotFoundError:",
                                        "AssertionError:", "AttributeError:", "ImportError:",
                                        "ValueError:", "TypeError:", "FileNotFoundError:")):
                        print(line.replace(str(root), "<temporary>")[:190])
            if cmd[0] == "node":
                complete = {f"# tests {size}", f"# pass {size}", "# skipped 0", "# fail 0"} <= set(counts)
            else:
                complete = "OK" in counts and any(line.startswith(f"Ran {size} tests in ") for line in counts)
            results.append(run.returncode == 0 and complete)
            if not complete:
                print("Expected", size, "successful tests without skips in", title)
    print("Temporary source released", not root.exists())
    return 0 if all(results) and not root.exists() else 1


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("project", type=Path)
    cli.add_argument("--workspace", type=Path)
    versions = cli.add_mutually_exclusive_group()
    versions.add_argument("--e6k", action="store_true", help="Rehearse the B4.137 / E6k adapter")
    versions.add_argument("--e6", action="store_true", help="Use the separately pinned E6f rehearsal")
    args = cli.parse_args()
    extended = None
    if args.e6:
        import e6 as extended
    if args.e6k:
        import e6k as extended
    sys.exit(exercise(Path(__file__).resolve().parents[2], args.project.resolve(), args.workspace, recipe=extended))
