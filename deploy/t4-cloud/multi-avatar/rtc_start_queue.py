"""Bounded initial rate experiment. Only a disposable loopback calibration card."""
import asyncio

from rtc_first_interval import START, signal
from rtc_history_lab import HistoryTrial

LOCK = 'avatar-engine-rtc-b4137-locked.csv'
PROBES = (
    ('direct', 'clean', 'B'), ('udp', 'both', 'B'),
    ('tcp', 'clean', 'B'), ('tcp', 'both', 'B'),
    ('rate_only', 'clean', 'A'), ('rate_only', 'both', 'B'),
    ('weak', 'clean', 'B'), ('weak', 'both', 'A'),
)
SCENES = tuple((mode, fault) for mode, fault, _ in PROBES)
LIFETIME = 1.25


def plan():
    rows = []

    def add(group, position, mode, fault, arm):
        rows.append(dict(slot=f'S{len(rows):03d}', group=str(group), position=str(position),
                         mode=mode, fault=fault, seconds='20', arm=arm, config='slice',
                         axis='startup', history='1024', budget='A'))

    for i, case in enumerate(PROBES, 1):
        add(0, i, *case)
    for group, pair in enumerate((*SCENES, *reversed(SCENES)), 1):
        for i, arm in enumerate('ABBA', 1):
            add(group, i, *pair, arm)
    return rows


def anchor(item):
    if item['axis'] != 'startup' or item['history'] != '1024' or item['budget'] != 'A':
        raise ValueError('History and repeat policy must be held fixed')
    return dict(item, axis='cap', arm='A')


def provisional_bps(receive):
    if type(receive) is not int or not 4_800_000 <= receive <= 6_300_000:
        raise ValueError('Expected a classified loopback bottleneck')
    return max(5_000_000, min(5_800_000, receive * 94 // 1_000_000 * 10_000))


class InitialRate:
    """Event-loop owner. A native update, even a numerically identical one, wins."""
    def __init__(self, arm, *, later=None):
        if arm not in ('A', 'B'):
            raise ValueError('Unregistered arm')
        self.arm = arm
        self.later = later
        self.first = self.owner = self.timer = None
        self.seen = 0
        self.record = {}

    def sample(self, rx, tx, encoder):
        self.seen += 1
        if self.seen == 1:
            self.first = (rx, tx, encoder)
            return
        if self.seen != 2:
            return
        first, tx0, origin = self.first
        self.first = None
        if origin is not encoder or encoder is None:
            raise ValueError('Calibration sender changed')
        decision = signal(first, rx, tx0, tx)
        self.record.update(decision=decision, action='observe')
        if decision['reason'] != 'backlog' or self.arm == 'A':
            return
        inner = encoder.inner
        if (encoder.feedbacks or encoder.feedback_errors or encoder.encode_errors
                or inner.target_bitrate != START):
            self.record.update(action='superseded')
            return
        hint = provisional_bps(decision['receive_bps'])
        later = self.later or asyncio.get_running_loop().call_later
        self.owner = (encoder, inner, hint)
        self.record.update(action='applied', hint=hint, hint_us=encoder._stamp(),
                           hint_frame=encoder.frames)
        try:
            # Bypass the REMB observation setter. Do not manufacture feedback.
            inner.target_bitrate = hint
            if inner.target_bitrate != hint:
                raise ValueError('Hint not accepted')
            self.timer = later(LIFETIME, self.release)
        except BaseException:
            self.release()
            raise

    def release(self):
        self.first = None
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self.owner is None:
            return
        encoder, inner, hint = self.owner
        self.owner = None
        if encoder.inner is not inner:
            reason = 'replaced'
        elif encoder.feedbacks or encoder.feedback_errors:
            reason = 'native'
        elif inner.target_bitrate != hint:
            reason = 'changed'
        else:
            inner.target_bitrate = START
            reason = 'expired' if inner.target_bitrate == START else 'failed'
        self.record.update(release=reason, release_us=encoder._stamp(),
                           release_frame=encoder.frames, release_updates=encoder.feedbacks,
                           release_target=encoder.inner.target_bitrate)


class StartupTrial(HistoryTrial):
    def __init__(self, item):
        super().__init__(anchor(item))
        self.initial = InitialRate(item['arm'])
        self.tap = None

    def install(self, pc, video, attach):
        from rtc_queue_card import CardTap
        super().install(pc, video, attach)
        encoder = getattr(video, '_RTCRtpSender__encoder')
        self.tap = CardTap(encoder.inner)

    def finish(self):
        try:
            self.initial.release()
        finally:
            if self.tap is not None:
                self.tap.detach()

    def analyze(self, card):
        if self.initial.seen != 21 or self.tap is None:
            raise ValueError('Incomplete observation')
        return dict(**self.initial.record, pictures=self.tap.analyze(card))
