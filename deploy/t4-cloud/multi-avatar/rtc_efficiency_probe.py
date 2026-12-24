"""Compare only isolated NVENC configurations on the same D render.
No encoder defaults are modified. The probe exits on a missing option or frame.
"""
import json
from pathlib import Path
import sys

if 'PairedEncode' not in globals():
    from rtc_encode_probe import PairedEncode


# Each value pins a bitrate in kbit/s and an explicit options delta.
PROFILES = {
    'unchanged': (8000,{}),
    'p7same': (8000,{'preset':'p7','multipass':'fullres'}),
    'p7mid': (6800,{'preset':'p7','multipass':'fullres'}),
    'p7weak': (5400,{'preset':'p7','multipass':'fullres'}),
    'p6weak': (5400,{'preset':'p6','multipass':'fullres'}),
    'p7vbr': (6000,{'preset':'p7','multipass':'fullres','rc':'vbr','maxrate':'8000k','bufsize':'1600k'}),
    'p7quality': (8000,{'preset':'p7','multipass':'fullres','rc':'vbr','cq':'20','maxrate':'8000k','bufsize':'1600k'}),
}


def source(name,reverse=False):
    from rtc_encode_probe import source as pair_source
    if name not in PROFILES or type(reverse) is not bool:
        raise ValueError('Unrecognized isolated NVENC test')
    prefix=pair_source().rsplit("if __name__=='__main__':",1)[0]
    code=(prefix+'\nselected_case='+repr((name,reverse))+'\n'
          +Path(__file__).read_text(encoding='utf8'))
    compile(code,'efficiency-probe','exec')
    return code


def chroma_error(a,b):
    import cv2
    import numpy as np
    def plane(frame,k):
        if frame.format.name!='yuv420p':
            raise ValueError('Expected planar YUV420')
        p=frame.planes[k]
        return np.frombuffer(p,dtype=np.uint8).reshape(-1,p.line_size)[:frame.height//2,:frame.width//2]
    pixels=a.width*a.height//2
    return round(sum(cv2.norm(plane(a,k),plane(b,k),cv2.NORM_L1) for k in (1,2))/pixels,6)


class ProfilePair(PairedEncode):
    def __init__(self,name,reverse=False):
        super().__init__()
        self.name=name
        self.reverse=reverse
        self.settings=PROFILES[name]
        self.contexts={}

    def configure(self,arm,enc):
        if enc.target_bitrate!=8_000_000:
            raise RuntimeError('Unexpected reference rate')
        if arm=='A' or self.name=='unchanged':
            enc.open_display()
        else:
            rate,options=self.settings
            enc.target_bitrate=rate*1000
            ctx=enc._new_codec(1080,1920)
            if (ctx.gop_size!=100 or ctx.options.get('rc')!='cbr'
                    or ctx.options.get('preset')!='p4' or ctx.options.get('bf')!='0'):
                raise RuntimeError('Unexpected reference configuration')
            ctx.options={**ctx.options,**options}
            ctx.open()
            if any(k in ctx.options for k in options):
                raise RuntimeError('Unused profile option')
            enc.codec=ctx
        self.contexts[arm]=enc.codec

    def open(self):
        super().open()
        if self.reverse:
            self.codecs.reverse()

    def telemetry(self,row,src,decoded,encoder,nals,elapsed):
        if self.contexts[row['arm']] is not encoder.codec:
            raise RuntimeError('Context unexpectedly replaced')
        row.update(encode_us=(elapsed+500)//1000,nals=len(nals),uv_mae=chroma_error(src,decoded),
                   filler=sum(4+len(n) for n in nals if n[0]&31==12))

    def finish(self,n):
        if len(self.rows)!=2*n or n!=156:
            raise RuntimeError('Incomplete render')
        for arm,enc,_,dec in self.codecs:
            rate=8000 if arm=='A' else self.settings[0]
            if dec.decode(None) or enc.target_bitrate!=rate*1000:
                raise RuntimeError('Unexpected tail or changed target')
        if self.reverse:
            for i in range(0,len(self.rows),2):
                self.rows[i],self.rows[i+1]=self.rows[i+1],self.rows[i]
        return self.rows


def paired_efficiency(pcm,render,name,reverse):
    root=Path('/formal')
    if not (root/'.validating').is_file() or (root/'activated.json').exists():
        raise RuntimeError('Isolated validation required')
    sys.path.insert(0,str(root/'avatar-2d/experiments/qwen-realtime-v2'))
    test=ProfilePair(name,reverse)
    result=render(pcm,observe=test.observe,moving=True)
    return dict(profile=name,reverse=reverse,frames=result['frames'],pairs=test.finish(result['frames']))


if __name__=='__main__':
    result=paired_efficiency(Path(sys.argv[1]).read_bytes(),pose_run,*selected_case)
    print('POSE_RESULT',json.dumps(result,allow_nan=False))
