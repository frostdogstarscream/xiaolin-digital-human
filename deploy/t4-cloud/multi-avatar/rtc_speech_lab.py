"""Opt-in readout of decoded calibration speech, only on the isolated loopback."""

from hashlib import sha256

from rtc_history_lab import HistoryTrial

LOCK = 'avatar-engine-rtc-b4140-locked.csv'
PROBES = (
    ('direct', 'clean', 'A', 'original'), ('direct', 'clean', 'B', 'original'),
    ('direct', 'clean', 'B', 'masked'), ('udp', 'both', 'B', 'original'),
    ('tcp', 'both', 'B', 'original'), ('rate_only', 'both', 'B', 'original'),
    ('weak', 'both', 'B', 'original'),
)
SCENES = (('direct', 'clean'), ('udp', 'both'), ('tcp', 'clean'), ('tcp', 'both'),
          ('rate_only', 'clean'), ('rate_only', 'both'), ('weak', 'clean'), ('weak', 'both'))
# One leading, trailing, interior and whole-utterance control. Rounds 1/6 intact.
MASK = ((0, 0), (0, 280), (2080, 3074), (960, 1120), (0, 3074), (0, 0))
CLIP = 'e225caad1e191c604f15eeee6508c549d7dcf116ee9466e8859c1fbb7c624fba'


def plan():
    rows = []

    def add(group, position, mode, fault, arm, phrase='original'):
        rows.append(dict(slot=f'C{len(rows):03d}', group=str(group), position=str(position),
                         mode=mode, fault=fault, seconds='20', arm=arm, config='slice',
                         axis='decoded', history='1024', budget='A', phrase=phrase))

    for i, probe in enumerate(PROBES, 1):
        add(0, i, *probe)
    for group, case in enumerate((*SCENES, *reversed(SCENES)), 1):
        for i, arm in enumerate('ABBA', 1):
            add(group, i, *case, arm)
    return rows


def anchor(item):
    if item not in plan():
        raise ValueError('Unregistered calibration')
    return dict(item, axis='cap', arm='A')


def masked(raw):
    if len(raw) != 98344 or sha256(raw).hexdigest() != CLIP:
        raise ValueError('Calibration only')
    parts = []
    for start, stop in MASK:
        # 16 kHz PCM, 2 bytes per sample, no rounding to a packet boundary.
        lo, hi = start * 32, min(stop * 32, len(raw))
        parts.append(raw[:lo] + bytes(hi - lo) + raw[hi:])
    return b''.join(parts)


class SpeechTrial(HistoryTrial):
    def __init__(self, item):
        super().__init__(anchor(item))
        self.observe = item['arm'] == 'B'
        self.phrase = item['phrase']

    def prepare(self, raw):
        return masked(raw) if self.phrase == 'masked' else raw

    def report(self):
        return dict(super().report(), observed=int(self.observe), phrase=self.phrase)
