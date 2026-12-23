"""Read-only check of the saved D release, without checking it out or contacting a host."""
import hashlib
from pathlib import Path
import re
import subprocess

RELEASE = "1e0b9ee8e5b2"
REVISION = "95053722634103b699ce3e3a0cc144cf8a32e015"
BRANCH = "refs/heads/codex/peizong-6444-" + RELEASE
HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
MANIFEST = HERE / "baselines" / ("peizong-" + RELEASE + ".sha256")


def git(*args):
    return subprocess.check_output(["git", "-C", str(PROJECT), *args])


def verify():
    # The referenced files are Git blobs. Never invoke filters or read local
    # runtime settings, model weights or a database from the working directory.
    ref = git("rev-parse", "--verify", BRANCH + "^{commit}").decode().strip()
    if ref != REVISION:
        raise ValueError("Saved release branch moved")
    rel = MANIFEST.relative_to(PROJECT).as_posix()
    data = git("cat-file", "blob", ref + ":" + rel)
    if MANIFEST.read_bytes().replace(b"\r\n", b"\n") != data:
        raise ValueError("Release manifest changed")
    files = set()
    for line in data.decode("utf-8").splitlines():
        expected, name = line.split("  ", 1)
        if (not re.fullmatch(r"(?:avatar-2d|deploy)/[a-zA-Z0-9_./-]+", name)
                or ".." in name.split("/") or name in files):
            raise ValueError("Invalid manifest entry")
        files.add(name)
        blob = git("cat-file", "blob", ref + ":" + name)
        if hashlib.sha256(blob.replace(b"\r\n", b"\n")).hexdigest() != expected:
            raise ValueError("Source mismatch " + name)
    if len(files) != 33:
        raise ValueError("Incomplete saved D release")
    return len(files)


if __name__ == "__main__":
    print("VERIFIED", RELEASE, REVISION, verify(), "files")
