"""Ownership rules for Seeduplex kiosk replies, independent of VAD and rendering."""
from collections import deque
import re


def response_id(event):
    value = event.get("response_id") or (event.get("response") or {}).get("id")
    return value if isinstance(value, str) and 0 < len(value) <= 256 else None


class ReplayedCommand:
    """One local stop plus a question, possibly split into two upstream ASR items.

    Eligibility follows the voiced byte boundary of this specific replay.
    New live microphone audio never extends it. Never suppress a later stop.
    """
    def __init__(self, prefixes, pending_bytes):
        self.prefixes = prefixes
        self.remaining = pending_bytes
        self.start = None

    def hold(self, item, meta):
        if self.start or self.remaining <= 0:
            return False
        self.start = dict(type="input_audio_buffer.speech_started", item_id=item, **meta)
        return True

    def duplicate(self, transcript):
        text = re.sub(r'[\s，。！？、,.!?:：]', '', str(transcript or ''))
        return self.remaining > 0 and text in self.prefixes


class KioskReplies:
    """Filter delayed frames from a previous request without resubmitting audio.

    Seeduplex may omit identifiers for audio chunks and cancellation acknowledgments.
    A cancellation is terminal locally, even when its acknowledgment never arrives.
    """

    def __init__(self):
        self.retired = deque(maxlen=128)
        self.cancelled = deque(maxlen=16)
        self.muted = False
        self.audio_done = False
        self.require_start = False
        self.rejected = 0

    def release(self, rid):
        if rid and rid not in self.retired:
            self.retired.append(rid)
        self.audio_done = False

    def cancel(self, rid):
        self.release(rid)
        if rid:
            self.cancelled.append(rid)
        self.muted = True
        self.require_start = True

    def next_input(self, previous):
        if previous:
            self.release(previous)
            self.require_start = True
        self.muted = False

    def accept(self, event, active):
        if self._accept(event, active):
            return True
        self.rejected += 1
        return False

    def _accept(self, event, active):
        kind = event["type"]
        rid = response_id(event)
        if kind == "response.canceled":
            if rid in self.cancelled:
                self.cancelled.remove(rid)
                return False
            if not rid and self.cancelled:
                self.cancelled.popleft()
                return False
        if self.muted or rid in self.retired or (rid and active and rid != active):
            return False
        if kind in ("response.done", "response.canceled"):
            return bool(active)
        if kind == "response.output_audio.started":
            if self.audio_done or (self.require_start and not rid):
                return False
            self.require_start = False
        if kind == "response.output_audio.delta":
            if self.audio_done or (not rid and (self.require_start or (not active and self.retired))):
                return False
            if rid:
                self.require_start = False
        if kind == "response.output_audio.done":
            if self.audio_done or not active or (self.require_start and not rid):
                return False
            self.audio_done = True
        return True
