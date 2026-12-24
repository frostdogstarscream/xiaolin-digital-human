"""Isolated GPU comparisons only. No SDP is edited and no payload is exported."""
import json
from pathlib import Path
import sys

if 'ProfilePair' not in globals():
    from rtc_efficiency_probe import ProfilePair


CASES={
    'p4main68': ('Main',6800,'p4'),
    'p4high68': ('High',6800,'p4'),
    'p7main68': ('Main',6800,'p7'),
    'p7high68': ('High',6800,'p7'),
    'p7high62': ('High',6200,'p7'),
    'p7high54': ('High',5400,'p7'),
}
INDICATORS={'Baseline':66,'Main':77,'High':100}


def source(name,reverse=False):
    from rtc_efficiency_probe import source as original
    if name not in CASES or type(reverse) is not bool:
        raise ValueError('Unrecognized profile test')
    base=original('unchanged',False).rsplit("if __name__=='__main__':",1)[0]
    code=base+'\nselected_case='+repr((name,reverse))+'\n'+Path(__file__).read_text(encoding='utf8')
    compile(code,'h264-profile-observer','exec')
    return code


def check_sets(nals,profile):
    headers=[n for n in nals if n[0]&31==7]
    if any(len(n)<4 or n[1]!=INDICATORS[profile] or n[3]!=42 for n in headers):
        raise RuntimeError('Unexpected H.264 sequence parameters')
    return len(headers)


class ProfileTest(ProfilePair):
    def __init__(self,name,reverse=False):
        super().__init__('unchanged',reverse)
        self.name=name
        self.profile,rate,self.preset=CASES[name]
        self.settings=rate,{}
        self.seen={'A':0,'B':0}

    def configure(self,arm,enc):
        if arm=='A':
            return super().configure(arm,enc)
        if enc.target_bitrate!=8_000_000:
            raise RuntimeError('Unexpected starting rate')
        enc.target_bitrate=self.settings[0]*1000
        ctx=enc._new_codec(1080,1920)
        if (ctx.gop_size!=100 or ctx.options.get('rc')!='cbr' or ctx.options.get('profile')!='baseline'
                or ctx.options.get('preset')!='p4' or ctx.options.get('bf')!='0'):
            raise RuntimeError('Unexpected encoder configuration')
        options=dict(profile=self.profile.lower(),preset=self.preset)
        if self.preset=='p7':
            options['multipass']='fullres'
        ctx.profile=self.profile
        ctx.options={**ctx.options,**options}
        ctx.open()
        if any(k in ctx.options for k in options):
            raise RuntimeError('Unused profile option')
        enc.codec=ctx
        self.contexts[arm]=ctx

    def telemetry(self,row,src,decoded,encoder,nals,elapsed):
        arm=row['arm']
        profile='Baseline' if arm=='A' else self.profile
        headers=check_sets(nals,profile)
        self.seen[arm]+=headers
        if not self.seen[arm]:
            raise RuntimeError('Missing initial H.264 sequence parameters')
        super().telemetry(row,src,decoded,encoder,nals,elapsed)
        row.update(sequence_headers=headers,profile_idc=INDICATORS[profile],level_idc=42)


def paired_profile(pcm,render,name,reverse):
    root=Path('/formal')
    if not (root/'.validating').is_file() or (root/'activated.json').exists():
        raise RuntimeError('Isolated validation required')
    sys.path.insert(0,str(root/'avatar-2d/experiments/qwen-realtime-v2'))
    test=ProfileTest(name,reverse)
    result=render(pcm,observe=test.observe,moving=True)
    return dict(profile=name,reverse=reverse,frames=result['frames'],pairs=test.finish(result['frames']))


if __name__=='__main__':
    result=paired_profile(Path(sys.argv[1]).read_bytes(),pose_run,*selected_case)
    print('POSE_RESULT',json.dumps(result,allow_nan=False))
