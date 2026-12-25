"""Replay measured bitrate transitions on two encoders fed identical source frames."""
import json
from pathlib import Path
import sys

if 'ProfilePair' not in globals():
    from rtc_efficiency_probe import ProfilePair


# Number of completed frames before the low target and before restoring 8 Mbps.
# Values here are probes, not a bandwidth estimator or a cap for real sessions.
PATHS = dict(equal=(156,156), frame118=(118,156), sustained=(20,156), return80=(20,80))
HIGH, LOW = 8_000_000, 500_000


def schedule(name, i):
    first, end = PATHS[name]
    return LOW if first <= i < end else HIGH


def source(name, reverse=False):
    from rtc_efficiency_probe import source as original
    if name not in PATHS or type(reverse) is not bool:
        raise ValueError('Unregistered transition')
    common = original('unchanged').rsplit("if __name__=='__main__':",1)[0]
    script = common + "\nselected_case=" + repr((name,reverse)) + "\n" + Path(__file__).read_text(encoding="utf8")
    compile(script, 'rate-transition', 'exec')
    return script


class TransitionPair(ProfilePair):
    def __init__(self, name, reverse):
        super().__init__('unchanged', reverse)
        self.scenario = name

    def observe(self, i, image, box):
        if len(self.rows) != 2*i or not 0 <= i < 156:
            raise RuntimeError('Pose out of order')
        if not self.codecs:
            self.open()
        for arm, encoder, _, _ in self.codecs:
            if arm == 'B' and schedule(self.scenario,i) != encoder.target_bitrate:
                encoder.target_bitrate = schedule(self.scenario,i)
        super().observe(i,image,box)

    def telemetry(self, row, src, decoded, encoder, nals, elapsed):
        super().telemetry(row,src,decoded,encoder,nals,elapsed)
        # An actual driver's output rate can differ. Keep both byte volume and context.
        headers = [n for n in nals if n[0]&31 == 7]
        if any(len(x)<4 or x[1]!=66 or x[3]!=42 for x in headers):
            raise RuntimeError('Unexpected bitstream profile or level')
        row.update(sequence_headers=len(headers), payload=sum(map(len,nals)))

    def finish(self, n):
        if n!=156 or len(self.rows)!=312:
            raise RuntimeError('Incomplete replay')
        for arm, enc, _, decoder in self.codecs:
            target = HIGH if arm=='A' else schedule(self.scenario,n-1)
            if decoder.decode(None) or enc.target_bitrate!=target or enc.codec is not self.contexts[arm]:
                raise RuntimeError('Unexpected tail or final context')
        if self.reverse:
            for i in range(0,len(self.rows),2):
                self.rows[i],self.rows[i+1]=self.rows[i+1],self.rows[i]
        return self.rows


def replay(pcm, render, name, reverse):
    root=Path('/formal')
    if not (root/'.validating').is_file() or (root/'activated.json').exists():
        raise RuntimeError('Validation only')
    if name not in PATHS or type(reverse) is not bool:
        raise ValueError('Unknown probe')
    sys.path.insert(0,str(root/'avatar-2d/experiments/qwen-realtime-v2'))
    test=TransitionPair(name,reverse)
    result=render(pcm,observe=test.observe,moving=True)
    return dict(profile=name, reverse=reverse, frames=result['frames'], pairs=test.finish(result['frames']))


if __name__=='__main__':
    result=replay(Path(sys.argv[1]).read_bytes(),pose_run,*selected_case)
    print('POSE_RESULT',json.dumps(result,allow_nan=False))
