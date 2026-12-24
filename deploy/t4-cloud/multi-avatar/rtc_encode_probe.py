"""Pair two NVENC outputs from one in-memory render. No image, PCM or NAL export."""
from fractions import Fraction
import json
import time
from pathlib import Path
import sys


def source():
    """Send with the existing validation-only pose harness over standard input."""
    root = Path(__file__).resolve().parent
    before, marker, _ = (root/"render_pose_probe.py").read_text(encoding="utf8").partition("if __name__ == '__main__':")
    if not marker:
        raise ValueError("Missing pose entry point")
    script = before+"\npose_run=run\n"+Path(__file__).read_text(encoding="utf8")
    compile(script,"paired-codec","exec")
    return script


def region(rect, mouth, width=1080, height=1920):
    x0,y0,x1,y1=map(float,rect)
    if mouth:
        x0,x1=x0+(x1-x0)*57/256,x0+(x1-x0)*199/256
        y0,y1=y0+(y1-y0)*138/256,y0+(y1-y0)*227/256
    x0,y0=max(0,round(x0)),max(0,round(y0))
    x1,y1=min(width,round(x1)),min(height,round(y1))
    if x1-x0<16 or y1-y0<16:
        raise ValueError("Empty quality region")
    return slice(y0,y1),slice(x0,x1)


def compare(a,b):
    """Full-precision PSNR and mean of non-overlapping 8x8 SSIM blocks in luma."""
    import cv2
    import numpy as np
    if a.ndim!=2 or a.shape!=b.shape or a.dtype!=np.uint8 or b.dtype!=np.uint8 or min(a.shape)<8:
        raise ValueError("Matching luma planes required")
    height,width=(dim//8*8 for dim in a.shape)
    size=(width//8,height//8)
    a,b=a.astype(np.float32),b.astype(np.float32)
    def mean(x):
        return cv2.resize(x[:height,:width],size,interpolation=cv2.INTER_AREA)
    ma,mb=mean(a),mean(b)
    va,vb=np.maximum(0,mean(a*a)-ma*ma),np.maximum(0,mean(b*b)-mb*mb)
    cov=mean(a*b)-ma*mb
    c1,c2=(.01*255)**2,(.03*255)**2
    ssim=(2*ma*mb+c1)*(2*cov+c2)/((ma*ma+mb*mb+c1)*(va+vb+c2))
    mse=float(np.mean((a-b)**2,dtype=np.float64))
    # Use an explicit equality flag for bit-exact identical patches.
    return dict(psnr=round(float(10*np.log10(255**2/mse)),4) if mse else None,
                equal=int(mse==0),ssim8=round(float(np.clip(ssim,-1,1).mean()),7))


def luma(frame):
    import numpy as np
    plane=frame.planes[0]
    return np.frombuffer(plane,dtype=np.uint8).reshape(-1,plane.line_size)[:frame.height,:frame.width]


class PairedEncode:
    def __init__(self):
        self.codecs = []
        self.rows = []
        self.last = {}
        self.clock = Fraction(1,90000)

    def configure(self, arm, enc):
        from rtc_transport import RelayEncoder
        enc.open_display()
        if enc.target_bitrate!=8_000_000:
            raise RuntimeError('Unexpected starting rate')
        hint = RelayEncoder.wrap(enc) if arm=='B' else None
        if hint:
            hint.begin()
        return hint

    def open(self):
        import av
        import cv2
        from aiortc import codecs
        import encoder50
        from video_policy import adaptive_nvenc
        cv2.setNumThreads(1)
        if encoder50.configure()!='h264_nvenc':
            raise RuntimeError('Expected NVENC')
        cls = adaptive_nvenc(codecs.H264Encoder, allow_network_trials=False)
        for arm in ('A','B'):
            enc = cls()
            hint=self.configure(arm,enc)
            dec=av.CodecContext.create('h264','r')
            dec.thread_count=1
            self.codecs.append((arm,enc,hint,dec))

    def observe(self,i,image,box):
        import av
        import cv2
        if not self.codecs:
            self.open()
        src = av.VideoFrame.from_ndarray(image,format='bgr24').reformat(format='yuv420p')
        src.pts,src.time_base=i*1800,self.clock
        ref = luma(src)
        regions = {'image':(slice(None),slice(None)),'face':region(box,False),'mouth':region(box,True)}
        for arm,encoder,hint,decoder in self.codecs:
            target=encoder.target_bitrate
            start=time.perf_counter_ns()
            nals=list(encoder._encode_frame(src,False))
            elapsed=time.perf_counter_ns()-start
            if hint:
                hint.sent()
            if not nals:
                raise RuntimeError('Delayed frame')
            packet=av.Packet(b''.join(b'\0\0\0\1'+bytes(n) for n in nals))
            packet.pts,packet.dts,packet.time_base=src.pts,src.pts,self.clock
            frames=decoder.decode(packet)
            if len(frames)!=1 or frames[0].pts!=src.pts or (frames[0].width,frames[0].height)!=(1080,1920):
                raise RuntimeError('Frame order, geometry or codec delay mismatch')
            reconstructed=luma(frames[0])
            row=dict(i=i,arm=arm,target=target,reported=encoder.codec.bit_rate,
                     bytes=packet.size,idr=int(any((n[0]&31)==5 for n in nals)))
            if hasattr(self,'telemetry'):
                self.telemetry(row,src,frames[0],encoder,nals,elapsed)
            for name,roi in regions.items():
                quality=compare(ref[roi],reconstructed[roi])
                row.update({name+'_'+k:v for k,v in quality.items()})
            for name,picture in (('source',ref),('decoded',reconstructed)):
                patch=cv2.resize(picture[regions['mouth']],(142,89),interpolation=cv2.INTER_AREA)
                key=(arm,name)
                if key in self.last:
                    row[name+'_motion']=round(float(cv2.absdiff(self.last[key],patch).mean()),5)
                self.last[key]=patch
            self.rows.append(row)

    def finish(self,n):
        if len(self.rows)!=2*n or n<=100:
            raise RuntimeError('Incomplete paired render')
        for _,encoder,hint,decoder in self.codecs:
            if decoder.decode(None) or encoder.target_bitrate!=8_000_000:
                raise RuntimeError('Unexpected tail or persistent target change')
            if hint and (hint.frames,hint.reason)!=(50,2):
                raise RuntimeError('Expected 50 startup frames')
        return self.rows


def run_pair(pcm,render):
    root=Path('/formal')
    if not (root/'.validating').is_file() or (root/'activated.json').exists():
        raise RuntimeError('Isolated trial required')
    sys.path.insert(0,str(root/'avatar-2d/experiments/qwen-realtime-v2'))
    test=PairedEncode()
    result=render(pcm,observe=test.observe,moving=True)
    result['pairs']=test.finish(result['frames'])
    return result


if __name__=='__main__':
    if 'pose_run' not in globals():
        from render_pose_probe import run as pose_run
    print('POSE_RESULT',json.dumps(run_pair(Path(sys.argv[1]).read_bytes(),pose_run),allow_nan=False))
