"""Package the short, allocation-instrumented standby diagnostic only."""
from pathlib import Path
from zipfile import ZipFile

from render_variant import write
from voice_trial_package import GW, digest, manifest

PARENT = "d4fced41ce015b290f13b429f10b692e25a90c7d13025b065e996f6e9b55958f"
MONITOR = "c078f1aeb362046bbe34c4411f4c381dcb8c187118487229be0d8384a8ac2bed"


def once(src,before,after):
    if src.count(before)!=1:
        raise ValueError("Unexpected patch anchor")
    return src.replace(before,after)


def instrument(body):
    if digest(body)!=MONITOR:
        raise ValueError("Expected the B4.9 monitor")
    src=body.decode("utf8")
    src=once(src,"        self.zero_decode = 0","""        self.zero_decode = 0
        self.allocations = None""")
    src=once(src,"    def close(self):\n        if self.probe:","""    def close(self):
        if self.allocations:
            self.allocations.close()
        if self.probe:""")
    src=once(src,"        self.last = now","""        if validation and self.probe:
            if self.allocations is None and allocation_trial(Path('/formal'),os.environ):
                destination=self.directory/'validation-timing'/'allocations.jsonl'
                self.allocations=AllocationSamples(lambda row:enqueue(destination,row))
            if self.allocations:
                self.allocations.poll(now)
        self.last = now""")
    probe=Path(__file__).with_name('rtc_allocation_probe.py').read_text(encoding='utf8')
    src=src.rstrip()+'\n\n\n'+probe
    compile(src,'performance_monitor.py','exec')
    return src.encode("utf8")


def package(base,target):
    if target.exists() or base.is_symlink() or base.stat().st_size>2_000_000 or digest(base.read_bytes())!=PARENT:
        raise ValueError("Need a fresh target and the exact B4.9 build")
    with ZipFile(base) as z:
        files={key:z.read(key) for key in z.namelist() if key!='SHA256SUMS'}
        if len(files)+1!=len(z.namelist()) or manifest(files)!=z.read('SHA256SUMS'):
            raise ValueError("Bad trial archive")
    key=GW+'performance_monitor.py'
    files[key]=instrument(files[key])
    write(files,target)
    return digest(manifest(files))[:12]


def questions(raw):
    # Exercise both wakeups with the same pre/post questions and checks.
    text=raw.decode("utf8")
    text=once(text,"mode==='extended'?[7200000]","mode==='extended'?[1500000]")
    text=once(text,"mode==='extended'?[7200,1]","mode==='extended'?[1500,1]")
    return text.encode("utf8")
