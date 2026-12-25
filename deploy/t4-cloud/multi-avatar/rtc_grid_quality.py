"""Deterministic pairs on the *non-role* 1080p card, one fresh process per order."""
import argparse
from fractions import Fraction
import json
from pathlib import Path
from time import perf_counter_ns

from rtc_encode_probe import luma,compare
from rtc_efficiency_probe import chroma_error


def run(card,order,variant=None,offset=0):
    import av
    from aiortc import codecs
    import cv2
    from rtc_lab import Grid,prepare_encoder
    from video_policy import main_encoder, adaptive_nvenc

    from rtc_grid_variants import options,prepare
    if (offset not in (0,125) or order not in ('AA','AB','BA')
            or order=='AA' and variant is not None):
        raise ValueError('Unsupported order')
    cv2.setNumThreads(1)
    grid = Grid(card)
    for _ in range(offset):
        next(grid.frames)
    ceiling = options(variant)[0] if variant is not None else 6_800_000
    rows = []
    # Reuse one configuration of aiortc only in this disposable process.
    anchor = prepare_encoder().inner
    base = adaptive_nvenc(codecs.H264Encoder,allow_network_trials=False)
    if order=='AA':
        trial = base()
        trial.open_display()
    else:
        trial = main_encoder(base) if variant is None else prepare(base,variant)
    arms = {}
    for arm,encoder in [('A',anchor),('B',trial)]:
        decoder = av.CodecContext.create('h264','r')
        decoder.thread_count = 1
        arms[arm] = encoder,encoder.codec,decoder
    try:
        for i in range(250):
            source = next(grid.frames)
            source.pts,source.time_base = i*1800,Fraction(1,90000)
            reference = luma(source)
            for arm in ('BA' if order=='BA' else 'AB'):
                encoder,ctx,decoder = arms[arm]
                main = arm=='B' and order!='AA'
                target = ceiling if main else 8_000_000
                start = perf_counter_ns()
                units = list(encoder._encode_frame(source,False))
                elapsed = (perf_counter_ns()-start+500)//1000
                if (encoder.codec is not ctx or not units or ctx.bit_rate!=target
                        or encoder.target_bitrate!=target or ctx.gop_size!=100):
                    raise ValueError('Rate, context or delay changed')
                types = [unit[0]&31 for unit in units]
                key = 5 in types
                if key!=(i%100==0) or key!=(7 in types):
                    raise ValueError('Keyframe cadence')
                for n in units:
                    if (n[0]&31)==7 and (len(n)<4 or n[1]!=(77 if main else 66) or n[3]!=42):
                        raise ValueError('Unexpected SPS')
                packet = av.Packet(b''.join(b'\0\0\0\1'+bytes(n) for n in units))
                packet.pts,packet.dts,packet.time_base = source.pts,source.pts,source.time_base
                decoded, = decoder.decode(packet)
                if (decoded.pts!=i*1800 or (decoded.width,decoded.height)!=(1080,1920)
                        or decoded.format.name!='yuv420p'):
                    raise ValueError('Decode mismatch')
                recovered = luma(decoded)
                values = compare(reference,recovered)
                # Include a fixed central region, distinct from a mouth ROI.
                roi = compare(reference[480:1440,268:812],recovered[480:1440,268:812])
                rows.append(dict(i=i,arm=arm,rate=target,bytes=packet.size,idr=int(key),us=elapsed,
                                 uv=chroma_error(source,decoded),psnr=values['psnr'],ssim=values['ssim8'],
                                 center=roi['psnr'],center_ssim=roi['ssim8']))
        if any(dec.decode(None) for _,_,dec in arms.values()):
            raise ValueError('Delayed frames')
        if order!='AA' and (trial.sequence_headers!=3 or trial.main_failures!=0):
            raise ValueError('Incomplete Main SPS')
        return dict(order=order,variant=variant,offset=offset,av=av.__version__,opencv=cv2.__version__,rows=rows)
    finally:
        grid.stop()


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('card',type=Path)
    parser.add_argument('order',choices=['AA','AB','BA'])
    parser.add_argument('--variant')
    parser.add_argument('--offset',type=int,choices=(0,125),default=0)
    args = parser.parse_args()
    print(json.dumps(run(args.card,args.order,args.variant,args.offset),allow_nan=False,separators=(',',':')))
