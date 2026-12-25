"""Build only the two optional observers in a private copy of the B4.12 laboratory."""

from hashlib import sha256
from pathlib import Path


PINS = {
    "sealed/receiver.py": "253ef441173996b62a13d0295ce4e0d7272b2aa7ec79190089d5bb49f138e3c1",
    "sealed/rtc_trial_browser.cjs": "b58236b5f7f7b694edfff622ee65f2563b535e147b9e2147b20167358e720a71",
    "port.cjs": "f7e6203b2ddb30a4a5561a7097270b107874b7e31f161440187c5f87c698a63f",
    "run_flash.py": "d1700b4a5236250041f48ed6ca7c90aa91d1855eaa947ddb0d47288623f68332",
    "port94c.py": "a55cf0b910efb1887fb067f228c88e1cd398e8794d8026948c45be9269b93be6",
    "sealed/peizong_voice_test.cjs": "2943b157510f9f7b0218fadefa16035e798d3420ecc920345fb0929c5d78921e",
    "B.zip": "24c9dfd369c0e4a943fa90050a68c3ced4e68bb08e7138c62d55c870a29a00fe",
}


def once(s, before, after):
    if s.count(before) != 1:
        raise ValueError("Unexpected laboratory source")
    return s.replace(before, after, 1)


def modify_browser(source):
    source = once(source, "function instrument(p,mode)", "function instrument(p,mode,markers=false)")
    source = once(source, "p.addInitScript(limit=>{", "p.addInitScript(({limit,markers})=>{")
    source = once(source, "},maxFrames);", "},{limit:maxFrames,markers});")
    source = once(
        source,
        "if(trialFrames.length<limit)trialFrames.push(",
        "if(trialFrames.length<limit){trialFrames.push(",
    )
    return once(
        source,
        "Math.round(m.expectedDisplayTime)]);",
        """Math.round(m.expectedDisplayTime)]);
        if(markers){
          const t=m.rtpTimestamp;
          trialFrames[trialFrames.length-1].push(Number.isInteger(t)&&t>=0&&t<4294967296?(t&0xffffff):null);
        }
      }""",
    )


def observers(source):
    data = {}
    for name, value in PINS.items():
        f = source / name
        raw = f.read_bytes()
        if f.is_symlink() or sha256(raw).hexdigest() != value:
            raise ValueError("Changed B4.12 laboratory file " + name)
        if name not in ("port94c.py", "sealed/peizong_voice_test.cjs", "B.zip"):
            data[name] = raw.decode("utf8")
    browser = "sealed/rtc_trial_browser.cjs"
    data[browser] = modify_browser(data[browser])
    port = data["port.cjs"].replace(
        "../../runtime/avatar-engine-plan/deploy/t4-cloud/multi-avatar/rtc_trial_browser.cjs",
        "./sealed/rtc_trial_browser.cjs",
    )
    port = once(port, "||process.argv[3]);", "||process.argv[3],process.argv[4]==='1');")
    port = once(
        port,
        "globalThis.overflow=await p.evaluate(",
        "if(process.argv[4]==='1')globalThis.markerTicks=globalThis.trialFrames.map(row=>row.pop());"
        "globalThis.overflow=await p.evaluate(",
    )
    port = once(
        port,
        "r.frameTrace=globalThis.trialFrames;",
        "r.frameTrace=globalThis.trialFrames;r.markerTicks=globalThis.markerTicks;",
    )
    data["port.cjs"] = once(
        port,
        "frames:globalThis.trialFrames,",
        "frames:globalThis.trialFrames,markerTicks:globalThis.markerTicks,",
    )
    reader = data["sealed/receiver.py"]
    reader = mark_writes(reader)
    data["sealed/receiver.py"] = (
        reader + "\n" + Path(__file__).with_name("rtc_marker_reader.py").read_text("utf8")
    )
    runner = data["run_flash.py"]
    for original, modified in (
        ("connector=PressureConnector()", "connector=MarkerConnector()"),
        ("read_limit={'shallow':65536,'deep':524288}[test]", "read_limit={'plain':0,'marked':1}[test]"),
        ("record['pressure']=after['pressure']", "record['marker_reader']=after['pressure']"),
        ("'port.cjs'),key,mode]", "'port.cjs'),key,mode,str(read_limit)]"),
        ("'reader_probe':digest(receiver)", "'marker_flag':read_limit,'reader_probe':digest(receiver)"),
        ("dev/'deploy/t4-cloud/multi-avatar/rtc_trial_browser.cjs'", "root/'sealed/rtc_trial_browser.cjs'"),
    ):
        runner = once(runner, original, modified)
    data["run_flash.py"] = runner
    for name, s in data.items():
        if name.endswith(".py"):
            compile(s, name, "exec")
    return {k: v.encode("utf8") for k, v in data.items()}


def mark_writes(reader):
    return once(
        reader,
        "submitted = time.perf_counter()",
        "submitted = time.perf_counter()\n                        if hasattr(source, 'local_write'):\n"
        "                            source.local_write(submitted)",
    )
