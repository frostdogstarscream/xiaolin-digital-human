"""Keep a bounded in-memory copy of only the registered test card's first 20 s.

Compute objective coding error *after* stopping both peers. No original or
encoded image leaves this disposable process. Loss is assessed separately
by the browser. This cannot establish perceptual or lip-sync acceptance.
"""
from fractions import Fraction

COUNT = 1000
MAX_BYTES = 48 * 1024 * 1024


class CardTap:
    def __init__(self, inner):
        if {'_split_bitstream', '_encode_frame'} & vars(inner).keys():
            raise ValueError('Expected an unused calibration encoder')
        self.inner = inner
        self.rows = []
        self.used = 0
        self.error = False
        split, encode = inner._split_bitstream, inner._encode_frame

        def keep(data):
            if len(self.rows) < COUNT and not self.error:
                if (type(data) is not bytes or not data
                        or self.used + len(data) > MAX_BYTES):
                    self.error = True
                else:
                    self.rows.append((data, inner.codec.bit_rate))
                    self.used += len(data)
            return split(data)

        def picture(frame, force_keyframe):
            index = len(self.rows)
            if index < COUNT and (frame.pts != index * 1800 or frame.time_base != Fraction(1, 90000)):
                self.error = True
            yield from encode(frame, force_keyframe)
            if index < COUNT and len(self.rows) != index + 1:
                self.error = True

        inner._split_bitstream = self.split = keep
        inner._encode_frame = self.picture = picture

    def detach(self):
        inner = self.inner
        if inner is None:
            return
        if inner._encode_frame is not self.picture or inner._split_bitstream is not self.split:
            raise ValueError('Calibration tap changed')
        del inner._encode_frame, inner._split_bitstream
        self.inner = self.picture = self.split = None

    def analyze(self, card):
        if self.inner is not None or self.error or len(self.rows) != COUNT:
            raise ValueError('Missing encoded pictures')
        from rtc_lab import Grid
        grid = Grid(card)  # validates the card digest and source dimensions
        try:
            return analyze(grid.frames, self.rows)
        finally:
            grid.stop()
            self.rows.clear()


def selected(i):
    # Full resolution every frame through the hint and first recovery.
    # Thereafter sample at 10 Hz. Still decode and verify *every* frame.
    return i < 200 or i % 5 == 0


def analyze(source, pictures):
    import av
    import cv2
    from rtc_encode_probe import compare, luma
    from rtc_efficiency_probe import chroma_error

    cv2.setNumThreads(1)
    decoder = av.CodecContext.create('h264', 'r')
    decoder.thread_count = 1
    result = []
    for i, (encoded, rate) in enumerate(pictures):
        clean = next(source)
        packet = av.Packet(encoded)
        packet.pts = packet.dts = i * 1800
        packet.time_base = Fraction(1, 90000)
        decoded, = decoder.decode(packet)
        if (decoded.pts != packet.pts or (decoded.width, decoded.height) != (1080, 1920)
                or decoded.format.name != 'yuv420p' or decoded.is_corrupt):
            raise ValueError('Corrupt or delayed decode')
        row = dict(i=i, rate=rate, size=len(encoded), key=int(decoded.key_frame))
        if selected(i):
            a, b = luma(clean), luma(decoded)
            full = compare(a, b)
            center = compare(a[480:1440, 268:812], b[480:1440, 268:812])
            row.update(psnr=full['psnr'], ssim=full['ssim8'], uv=chroma_error(clean, decoded),
                       center=center['psnr'], center_ssim=center['ssim8'])
        result.append(row)
    if decoder.decode(None):
        raise ValueError('Unexpected codec delay')
    return result
