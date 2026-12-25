"""Produce a new, non-deployed trial from its exact parent archive."""
import argparse
from pathlib import Path
from zipfile import ZipFile

from render_variant import write
from voice_trial_package import GW, PROJECT, digest, manifest

B43 = "24c9dfd369c0e4a943fa90050a68c3ced4e68bb08e7138c62d55c870a29a00fe"
B416 = "61e5dc727d21b6b9cee882493b1f55cf4b20ee366f8aba36c49d6a8126ce63ba"
B432 = "09bcd2a1700cabc63b8738b4ba27189e09341621503b300962fbfcd1ac1260fa"
B439 = "04d5f66060d7261aac1f0bab4ca60f2a68744a731f8851cd207e5d983acbfab2"
PROOF_FILES = ("rtc_path_proof.py","rtc_path_proof.js")
PATCHES = {"path-events": ("demo.js","rtc_path_proof.js"),
           "path-proof": ("demo.js","gateway50.py")+PROOF_FILES,
           "stats-timeout": ("rtc_transport.py", "rtc_transport.js", "demo.js", "gateway50.py",
                             "video_policy.py", "performance_monitor.py", "performance_monitor.js",
                             "adaptive_endpoint.py"),
           "probe-deadline": ("rtc_transport.js",),
           "clock": ("rtc_transport.py", "video_policy.py"),
           "rates": ("rtc_transport.py", "video_policy.py"),
           "small": ("rtc_transport.py",), "margin": ("adaptive_endpoint.py", "gateway50.py"),
           "relay-start": ("rtc_transport.py", "video_policy.py"),
           "repair": ("rtc_transport.py", "video_policy.py"),
           "repair-budget": ("rtc_transport.py", "video_policy.py"),
           "repair-burst": ("rtc_transport.py", "video_policy.py"),
           "main": ("rtc_transport.py", "rtc_transport.js", "demo.js", "gateway50.py",
                    "video_policy.py", "performance_monitor.py", "adaptive_endpoint.py"),
           "relay-recovery": ("rtc_transport.py", "rtc_transport.js", "demo.js", "gateway50.py",
                              "video_policy.py", "performance_monitor.py", "adaptive_endpoint.py"),
           "align": ("rtc_transport.py", "rtc_transport.js", "performance_monitor.py", "video_policy.py"),
           "early": ("adaptive_endpoint.py", "gateway50.py"),
           "grace": ("adaptive_endpoint.py", "gateway50.py")}


def package(base, target, variant):
    parent = {"probe-deadline":B416,"path-proof":B432,"path-events":B439}.get(variant,B43)
    if base.is_symlink() or base.stat().st_size > 2_000_000 or digest(base.read_bytes()) != parent:
        version = {B416:"B4.16", B432:"B4.32",B439:"B4.39"}.get(parent,"B4.3")
        raise ValueError(version+" locked candidate required")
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
        added = variant=="path-proof" and name in PROOF_FILES
        if added == (key in files):
            raise ValueError("Unexpected parent layout")
        if added or files[key] != body:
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
