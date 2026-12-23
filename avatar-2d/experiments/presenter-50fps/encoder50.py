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
        def _encode_frame(self,frame,force_keyframe):
            if self.codec and (self.codec.width!=frame.width or self.codec.height!=frame.height or abs(self.target_bitrate-self.codec.bit_rate)/self.codec.bit_rate>.1):
                self.buffer_data=b'';self.buffer_pts=None;self.codec=None
            frame.pict_type=av.video.frame.PictureType.I if force_keyframe else av.video.frame.PictureType.NONE
            if self.codec is None:
                self.codec=av.CodecContext.create(backend,'w');self.codec.width=frame.width;self.codec.height=frame.height
                self.codec.bit_rate=self.target_bitrate;self.codec.pix_fmt='yuv420p'
                self.codec.framerate=fractions.Fraction(50);self.codec.time_base=fractions.Fraction(1,90000);self.codec.profile='Baseline'
                if backend=='h264_nvenc':
                    # A receiver missing its reference pictures needs a decoder
                    # refresh (IDR). An ordinary I picture may still be followed
                    # by pictures referring to the old GOP. Bound the interval
                    # to two seconds even if PLI feedback never arrives.
                    self.codec.gop_size=100
                    self.codec.options={'preset':'p4','tune':'ull','profile':'baseline','level':'4.2','rc':'cbr','zerolatency':'1','bf':'0','delay':'0','rc-lookahead':'0','forced-idr':'1'}
                    if os.getenv('XIAOLIN_VIDEO_RATE')=='5m':
                        self.codec.options={**self.codec.options,'maxrate':'6000k','bufsize':'600k'}
                else:self.codec.options={'level':'42','tune':'zerolatency','preset':'veryfast'};self.codec.thread_count=4
            data=b''.join(bytes(packet) for packet in self.codec.encode(frame))
            if data:yield from self._split_bitstream(data)
    codecs.H264Encoder=Encoder1080
    for codec in codecs.CODECS['video']:
        if codec.mimeType.lower()=='video/h264':
            profile=codec.parameters.get('profile-level-id')
            if profile:codec.parameters['profile-level-id']=profile[:-2]+'2a'
    return backend
