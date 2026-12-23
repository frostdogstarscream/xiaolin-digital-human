"""Process-local 1080p H.264/NVENC adapter; no package or vendor files modified."""
import os,fractions
import av
from aiortc import codecs
from aiortc.codecs import h264

def configure_rate():
    # Keep the negotiated format. Limit peaks with VBV only in explicit trials.
    limited=os.getenv('XIAOLIN_VIDEO_RATE')=='5m'
    h264.DEFAULT_BITRATE,h264.MAX_BITRATE=(5000000,6000000) if limited else (8000000,12000000)

def configure():
    backend=os.environ.get('XIAOLIN_VIDEO_ENCODER','h264_nvenc')
    if backend not in ('libx264','h264_nvenc'):raise ValueError('Unsupported video encoder')
    configure_rate()
    original=h264.H264Encoder
    class Encoder1080(original):
        def _new_codec(self,width,height):
            ctx=av.CodecContext.create(backend,'w');ctx.width=width;ctx.height=height
            ctx.bit_rate=self.target_bitrate;ctx.pix_fmt='yuv420p'
            ctx.framerate=fractions.Fraction(50);ctx.time_base=fractions.Fraction(1,90000);ctx.profile='Baseline'
            if backend=='h264_nvenc':
                # A receiver missing its reference pictures needs a decoder
                # refresh (IDR). An ordinary I picture may still be followed
                # by pictures referring to the old GOP. Bound the interval
                # to two seconds even if PLI feedback never arrives.
                ctx.gop_size=100
                ctx.options={'preset':'p4','tune':'ull','profile':'baseline','level':'4.2','rc':'cbr','zerolatency':'1','bf':'0','delay':'0','rc-lookahead':'0','forced-idr':'1'}
                if os.getenv('XIAOLIN_VIDEO_RATE')=='5m':
                    ctx.options={**ctx.options,'maxrate':'6000k','bufsize':'600k'}
            else:ctx.options={'level':'42','tune':'zerolatency','preset':'veryfast'};ctx.thread_count=4
            return ctx

        def open_display(self):
            # Open the hardware session without encoding a frame. The first
            # real frame still establishes the IDR, time base and picture order.
            if backend!='h264_nvenc' or self.codec is not None:
                raise RuntimeError('Cannot preopen this encoder')
            ctx=self._new_codec(1080,1920)
            ctx.open()
            self.codec=ctx

        def _encode_frame(self,frame,force_keyframe):
            if self.codec and (self.codec.width!=frame.width or self.codec.height!=frame.height or abs(self.target_bitrate-self.codec.bit_rate)/self.codec.bit_rate>.1):
                self.buffer_data=b'';self.buffer_pts=None;self.codec=None
            frame.pict_type=av.video.frame.PictureType.I if force_keyframe else av.video.frame.PictureType.NONE
            if self.codec is None:
                self.codec=self._new_codec(frame.width,frame.height)
            data=b''.join(bytes(packet) for packet in self.codec.encode(frame))
            if data:yield from self._split_bitstream(data)
    codecs.H264Encoder=Encoder1080
    for codec in codecs.CODECS['video']:
        if codec.mimeType.lower()=='video/h264':
            profile=codec.parameters.get('profile-level-id')
            if profile:codec.parameters['profile-level-id']=profile[:-2]+'2a'
    return backend
