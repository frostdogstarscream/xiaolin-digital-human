"""Count RTP sequence gaps in our disposable TURN/TCP test stream only.
No media, credentials, identifiers or addresses are written to disk.
"""


class SequenceCounts:
    def __init__(self):
        self.expected = None
        self.packets = self.missing = self.late = self.size = 0

    def observe(self, sequence, size):
        self.packets += 1
        self.size += size
        if self.expected is not None:
            jump = (sequence-self.expected) % 65536
            if jump > 32767:
                self.late += 1
                return
            self.missing += jump
        self.expected = (sequence+1) % 65536


class TurnFrames:
    def __init__(self):
        self.buffer = bytearray()
        self.streams = {}
        self.other = 0

    def feed(self, data):
        # TURN ChannelData is padded to four bytes on a stream transport.
        # Skip STUN and DTLS. Inspect only fixed RTP header fields.
        self.buffer.extend(data)
        while len(self.buffer) >= 4:
            channel = self.buffer[0] >> 6
            length = int.from_bytes(self.buffer[2:4], 'big')
            if channel not in (0, 1):
                raise ValueError("Invalid TURN framing")
            size = (20 if channel == 0 else 4) + ((length+3)//4)*4
            if len(self.buffer) < size:
                break
            if (channel == 1 and length >= 12 and self.buffer[4] >> 6 == 2
                    and not 192 <= self.buffer[5] <= 223):
                stream = bytes(self.buffer[12:16])
                if stream not in self.streams and len(self.streams) < 16:
                    self.streams[stream] = SequenceCounts()
                if stream in self.streams:
                    self.streams[stream].observe(int.from_bytes(self.buffer[6:8], 'big'), length)
            else:
                self.other += 1
            del self.buffer[:size]

    def snapshot(self):
        return [dict(packets=v.packets, missing=v.missing, late=v.late, size=v.size)
                for v in self.streams.values()]
