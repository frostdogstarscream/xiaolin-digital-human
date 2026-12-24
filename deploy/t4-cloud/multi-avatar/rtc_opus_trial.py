"""Build only from the locked B4.25 diagnostic. No deployed files are modified."""
from pathlib import Path
from zipfile import ZipFile

from render_variant import write
from rtc_allocation_trial import once
from voice_trial_package import GW, digest, manifest

PARENT = "7fd7f1c996540277aba0e50d6fa501c62abd9e62cd7f700d8dd0452c19a0085e"
MONITOR = "3d1b25e2998ef4570e4b31a0c44dabd832c7ed3b606697da2f98175c46b0008e"


def instrument(body):
    if digest(body) != MONITOR:
        raise ValueError("Expected the B4.25 monitor")
    src = body.decode("utf8")
    src = once(src, "        self.allocations = None",
               "        self.allocations = None\n        self.opus_arm = None")
    src = once(src, "    def start(self, *, validation=False):",
               """    def start(self, *, validation=False):
        self.opus_arm = _opus_trial.start(Path('/formal'), os.environ, validation)""")
    src = once(src, "        recover_video(self,pc,now,safe)", """        recover_video(self,pc,now,safe)
        if validation and self.opus_arm is not None:
            safe['opus_arm'] = self.opus_arm""")
    compat = Path(__file__).with_name("rtc_opus_compat.py").read_text(encoding="utf8")
    binding = Path(__file__).with_name("rtc_opus_binding.py").read_text(encoding="utf8")
    src += "\n" + compat + "\n" + once(binding, "from rtc_opus_compat import install", "")
    compile(src, "performance_monitor.py", "exec")
    return src.encode("utf8")


def package(base, target):
    if (target.exists() or target.is_symlink() or base.is_symlink() or base.stat().st_size > 2_000_000
            or digest(base.read_bytes()) != PARENT):
        raise ValueError("Need a fresh target and exact B4.25 archive")
    with ZipFile(base) as archive:
        files = {key: archive.read(key) for key in archive.namelist() if key != "SHA256SUMS"}
        if len(files) + 1 != len(archive.namelist()) or manifest(files) != archive.read("SHA256SUMS"):
            raise ValueError("Bad trial archive")
    key = GW + "performance_monitor.py"
    files[key] = instrument(files[key])
    write(files, target)
    return digest(manifest(files))[:12]
