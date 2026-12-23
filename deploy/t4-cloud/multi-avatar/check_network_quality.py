"""Read synthetic q3 WAV from stdin; isolated verified candidate only. Export numeric metrics only."""
import argparse,io,sys,wave,hashlib
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--recovery',action='store_true',help='Compare VBV and IDR cadence with the P0-18 stress profile')
parser.add_argument('--repeat',action='store_true',help='Compare two triggered IDRs with and without temporary backoff')
args=parser.parse_args()
from fractions import Fraction
from pathlib import Path
import av,cv2,numpy as np

ROOT=Path('/formal')
assert __debug__ and (ROOT/'verified.json').is_file() and not (ROOT/'activated.json').exists()
assert not (ROOT/'.validating').exists()
sys.path[:0]=[str(ROOT/'avatar-2d/experiments/presenter-50fps'),str(ROOT/'avatar-2d/experiments/presenter-v2-1080'),str(ROOT)]
import engine50
cv2.setNumThreads(1)
with wave.open(io.BytesIO(sys.stdin.buffer.read()),'rb') as f:
    assert f.getframerate()==16000 and f.getsampwidth()==2 and f.getnchannels()==1
    samples=np.frombuffer(f.readframes(f.getnframes()),'<i2').astype(float)
samples=np.pad(samples,(0,-len(samples)%320))
rms=np.sqrt(np.mean(samples.reshape(-1,320)**2,axis=1))
gain=min(27500/np.max(abs(samples)),1600/np.sqrt(np.mean(rms[rms>328]**2)))
voice=np.flatnonzero(rms*gain>328)
keep=np.ones(len(rms),dtype=bool)
for l,r in zip(voice,voice[1:]):
    if r-l>7:keep[l+4:r-3]=False
keep[:max(0,int(voice[0])-5)]=False
keep[voice[-1]+1:]=False
clip=(samples*gain).astype('<i2').reshape(-1,320)[keep]
assert hashlib.sha256(clip.tobytes()).hexdigest()=='dbe54bf61664e44deb0a293cab809340e9a1847ae4dfd5f374a05b779897601c'
p=engine50.Presenter(engine50.options('net-quality'),engine50.Assets(),lambda _:None)
assert p.batch_size==4 and p.assets.smooth_boxes is None
print('QUALITY init',len(clip),flush=True)
pcm=np.pad(np.tile(clip.astype(np.float32)/32768,(2,1)),((30,20),(0,0)))
frames=[]
for i in range(0,len(clip)*2,4):
    tokens=[('idle',j%len(p.assets.clips['idle'][1])) for j in range(i,i+4)]
    pred=p._infer(tokens,pcm[i:i+44].copy().ravel())
    # Render once; every preset receives identical I420 frames, including pose and lip motion.
    for token,y in zip(tokens,pred):
        bgr=p._compose(token,y)
        a,b,c,d=engine50.get_student_box256(p.assets.clips['idle'][1][token[1]],bgr.shape)
        # Match check_lip_alignment.py's lower-face region (not a lip landmark metric).
        x=int(a+(c-a)*57/256);x2=int(a+(c-a)*199/256)
        z=int(b+(d-b)*138/256);z2=int(b+(d-b)*227/256)
        frames.append((cv2.cvtColor(bgr,cv2.COLOR_BGR2YUV_I420),(z,z2,x,x2)))

def quality(a,b):
    # 11x11 Gaussian, sigma=1.5, Y-only SSIM; pool MSE across equal-weight frames for PSNR.
    a=a.astype(np.float32);b=b.astype(np.float32)
    blur=lambda t:cv2.GaussianBlur(t,(11,11),1.5)
    u,v=blur(a),blur(b)
    s=((2*u*v+6.5025)*(2*(blur(a*b)-u*v)+58.5225))/((u*u+v*v+6.5025)*(blur(a*a)-u*u+blur(b*b)-v*v+58.5225))
    return np.mean((a-b)**2),s[5:-5,5:-5].mean()
presets=[('default',rate,buf,50) for rate,buf in ((1050,210),(1500,240),(1800,288),(2200,352),(4000,800))]
if args.recovery:
    presets=[('ref',1800,288,50),('bounded',1800,216,40),('recovery',1800,216,40),('floor',1500,216,40)]
if args.repeat:
    presets=[('fixed-idr',1800,216,40),('adaptive-idr',1800,216,40)]
for mode,rate,buf,gop in presets:
    ctx=av.CodecContext.create('h264_nvenc','w')
    ctx.width,ctx.height=1080,1920
    ctx.framerate=Fraction(50);ctx.time_base=Fraction(1,90000)
    ctx.pix_fmt='yuv420p';ctx.profile='Baseline';ctx.gop_size=gop;ctx.bit_rate=rate*1000
    ctx.options={'preset':'p4','tune':'ull','profile':'baseline','level':'4.2','rc':'cbr','zerolatency':'1','bf':'0','delay':'0','rc-lookahead':'0','forced-idr':'1','bufsize':str(buf)+'k','maxrate':str(rate)+'k'}
    dec=av.CodecContext.create('h264','r');dec.thread_count=1
    sizes=[];errors=[]
    def measure(results):
        for rec in results:
            ref,(z,z2,x,x2)=frames[len(errors)]
            actual=rec.to_ndarray(format='yuv420p')
            errors.append(quality(ref[z:z2,x:x2],actual[z:z2,x:x2]))
    for i,(yuv,_) in enumerate(frames):
        im=av.VideoFrame.from_ndarray(yuv,format='yuv420p')
        im.pts=i*1800;im.time_base=ctx.time_base
        if mode=='recovery':
            if i==55:
                ctx.bit_rate=1500000
                im.pict_type=av.video.frame.PictureType.I
            if i==205:ctx.bit_rate=1800000
        if mode in ('fixed-idr','adaptive-idr') and i in (55,75):
            im.pict_type=av.video.frame.PictureType.I
        if mode=='adaptive-idr':
            if i==75:ctx.bit_rate=1650000
            if i==175:ctx.bit_rate=1800000
        for packet in ctx.encode(im):
            sizes.append(packet.size);measure(dec.decode(packet))
    for packet in ctx.encode(None):
        sizes.append(packet.size);measure(dec.decode(packet))
    measure(dec.decode(None))
    assert len(errors)==len(frames)==len(sizes)
    mse,ssim=np.array(errors).T
    prefix=['QUALITY']
    if mode!='default':
        prefix.extend([mode,rate,buf,gop,len(errors),round(np.mean(sizes)*.4),max(sizes),round(np.percentile(sizes,99))])
    else:
        prefix.extend([rate,buf,len(errors),round(np.mean(sizes)*.4),max(sizes)])
    print(*prefix,round(10*np.log10(65025/mse.mean()),3),round(float(ssim.mean()),5),round(float(np.percentile(ssim,5)),5),flush=True)
    del ctx,dec
