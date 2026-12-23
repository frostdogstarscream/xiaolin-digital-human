import time


class Stream:
    """Delay playback until 500 ms buffered. Preserve one final packet for finish_audio."""

    def __init__(self, session, turn, job, prepare):
        self.session, self.turn, self.job = session, turn, job
        self.prepare = prepare
        self.buf = bytearray()
        self.first = None
        self.sent = 0

    def __call__(self, chunk):
        if self.turn.get("cancelled") or self.session.turn is not self.turn:
            return
        self.buf.extend(chunk)
        if not self.first:
            if len(self.buf) < 16000:
                return
            self.prepare()
            self.first = self.job["first_pcm_at"] = time.monotonic()
        self.job["audio_bytes"] = self.sent + len(self.buf)
        while len(self.buf) > 3200:
            self.session.enqueue(self.job, bytes(self.buf[:3200]), end=False)
            del self.buf[:3200]
            self.job["delta_count"] += 1
            self.sent += 3200

    def finish(self, pcm):
        if not self.first or not self.buf or pcm[self.sent:] != self.buf:
            raise ValueError("stream discontinuity")
        self.job["pending"] = bytes(self.buf)
        self.session.finish_audio(self.job)
