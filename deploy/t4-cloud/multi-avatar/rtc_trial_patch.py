"""Produce a new, non-deployed trial from the exact B4.3 archive."""
import argparse
from pathlib import Path
from zipfile import ZipFile

from render_variant import write
from voice_trial_package import GW, PROJECT, digest, manifest

B43 = "24c9dfd369c0e4a943fa90050a68c3ced4e68bb08e7138c62d55c870a29a00fe"
PATCHES = {"rates": ("rtc_transport.py", "video_policy.py"),
           "small": ("rtc_transport.py",), "margin": ("adaptive_endpoint.py", "gateway50.py"),
           "relay-start": ("rtc_transport.py", "video_policy.py"),
           "repair": ("rtc_transport.py", "video_policy.py"),
           "main": ("rtc_transport.py", "rtc_transport.js", "demo.js", "gateway50.py",
                    "video_policy.py", "performance_monitor.py", "adaptive_endpoint.py"),
           "relay-recovery": ("rtc_transport.py", "rtc_transport.js", "demo.js", "gateway50.py",
                              "video_policy.py", "performance_monitor.py", "adaptive_endpoint.py"),
           "align": ("rtc_transport.py", "rtc_transport.js", "performance_monitor.py", "video_policy.py"),
           "early": ("adaptive_endpoint.py", "gateway50.py"),
           "grace": ("adaptive_endpoint.py", "gateway50.py")}


def package(base, target, variant):
    if base.is_symlink() or base.stat().st_size > 2_000_000 or digest(base.read_bytes()) != B43:
        raise ValueError("B4.3 locked candidate required")
    with ZipFile(base) as z:
        files = {k: z.read(k) for k in z.namelist() if k != "SHA256SUMS"}
        if len(files)+1 != len(z.namelist()) or z.read("SHA256SUMS") != manifest(files):
            raise ValueError("Archive mismatch")
    replaced = set()
    for name in PATCHES[variant]:
        key = GW + name
        source = PROJECT / key
        if source.is_symlink() or not source.is_file():
            raise ValueError("Missing source")
        body = source.read_bytes().replace(b"\r\n", b"\n")
        if files[key] != body:
            if key.endswith(".py"):
                compile(body, key, "exec")
            files[key] = body
            replaced.add(name)
    if replaced != set(PATCHES[variant]):
        raise ValueError("Expected exactly " + str(PATCHES[variant]))
    write(files, target)
    return digest(manifest(files))[:12]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=PATCHES)
    parser.add_argument("base", type=Path)
    parser.add_argument("target", type=Path)
    options = parser.parse_args()
    package(options.base, options.target, options.variant)
