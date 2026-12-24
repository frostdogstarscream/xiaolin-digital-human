"""Locked same-frame T4 measurements. No negotiation, network or encoder policy changes."""
import json
from pathlib import Path
import sys

if "ProfileTest" not in globals():
    from rtc_h264_probe import ProfileTest


# Reference, a near-target point and a six-way same-budget screen.
BUDGET_CASES = {
    "main68ref": (6800, {}),
    "main64": (6400, {}),
    "main54": (5400, {}),
    "main54full": (5400, {"multipass": "fullres"}),
    "main54refs": (5400, {"refs": "3"}),
    "main54p5": (5400, {"preset": "p5", "multipass": "qres"}),
    "main54aq": (5400, {"spatial-aq": "1", "aq-strength": "5"}),
    "main54buf": (5400, {"maxrate": "5400k", "bufsize": "540k"}),
}


def source(name, reverse=False):
    from rtc_h264_probe import source as original
    if name not in BUDGET_CASES or type(reverse) is not bool:
        raise ValueError("Unknown hardware profile")
    base = original("p4main68",False).rsplit("if __name__=='__main__':",1)[0]
    code = base + "\nselected_case=" + repr((name,reverse)) + "\n" + Path(__file__).read_text(encoding="utf8")
    compile(code, "capacity-probe", "exec")
    return code


class BudgetPair(ProfileTest):
    def __init__(self, name, reverse=False):
        super().__init__("p4main68", reverse)
        self.name = name
        self.settings = BUDGET_CASES[name]

    def configure(self, arm, enc):
        if arm == "A":
            return super().configure(arm, enc)
        rate, changes = self.settings
        if enc.target_bitrate != 8_000_000:
            raise RuntimeError("Unexpected reference rate")
        enc.target_bitrate = rate * 1000
        ctx = enc._new_codec(1080,1920)
        if ctx.gop_size != 100 or ctx.options != {
            "preset":"p4", "tune":"ull", "profile":"baseline", "level":"4.2",
            "rc":"cbr", "zerolatency":"1", "bf":"0", "delay":"0",
            "rc-lookahead":"0", "forced-idr":"1",
        }:
            raise RuntimeError("Unexpected reference configuration")
        options = {**ctx.options, "profile":"main", **changes}
        ctx.profile = "Main"
        ctx.options = options
        ctx.open()
        if (ctx.options or ctx.gop_size != 100 or ctx.bit_rate != rate * 1000
                or ctx.width != 1080 or ctx.height != 1920):
            raise RuntimeError("Unconsumed option or changed encoder context")
        enc.codec = self.contexts[arm] = ctx


def paired_capacity(pcm, render, name, reverse):
    root = Path("/formal")
    if not (root/".validating").is_file() or (root/"activated.json").exists():
        raise RuntimeError("Isolated validation required")
    sys.path.insert(0, str(root/"avatar-2d/experiments/qwen-realtime-v2"))
    test = BudgetPair(name,reverse)
    result = render(pcm,observe=test.observe,moving=True)
    return dict(profile=name, reverse=reverse, delta=test.settings[1], frames=result["frames"],
                pairs=test.finish(result["frames"]))


if __name__ == "__main__":
    result = paired_capacity(Path(sys.argv[1]).read_bytes(), pose_run, *selected_case)
    print("POSE_RESULT", json.dumps(result,allow_nan=False))
