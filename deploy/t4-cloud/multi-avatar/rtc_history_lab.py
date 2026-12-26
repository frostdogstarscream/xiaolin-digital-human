"""Account for each deliberately lost video packet in a disposable RTC lab.

Only original packets that were actually selected by the loss schedule
enter the trace. Sequence numbers are local correlation keys, never output.
"""
from time import perf_counter

from rtc_repair_lab import Loss, RepairTrial

LOCK = 'avatar-engine-rtc-b4134-locked.csv'
# ABBA changes only one setting. The 1,024 row is shared in configuration,
# but is always freshly measured in each distinct comparison.
CONFIGS = {
    'ring': {'A': (512, 'A'), 'B': (1024, 'A')},
    'cap': {'A': (1024, 'A'), 'B': (1024, 'B')},
}
PROBES = (
    ('ring', 'udp', 'both', 'A'), ('ring', 'tcp', 'both', 'B'),
    ('ring', 'rate_only', 'both', 'B'), ('ring', 'weak', 'both', 'A'),
    ('cap', 'tcp', 'both', 'B'), ('cap', 'weak', 'both', 'A'),
)
SCENES = (
    ('udp', 'both'), ('tcp', 'both'), ('rate_only', 'burst'),
    ('weak', 'burst'), ('rate_only', 'both'), ('weak', 'both'), ('weak', 'clean'),
)


def plan():
    rows = []

    def add(group, pos, axis, mode, fault, arm):
        history, budget = CONFIGS[axis][arm]
        rows.append(dict(slot=f'H{len(rows):03}', group=str(group), position=str(pos), axis=axis,
                         history=str(history), budget=budget, mode=mode, fault=fault,
                         seconds='20', arm=arm, config='slice'))

    for i, p in enumerate(PROBES, 1):
        add(0, i, *p)
    order = [(name, *scene) for i, scene in enumerate(SCENES)
             for name in (('ring','cap') if i % 2 == 0 else ('cap','ring'))]
    for group, condition in enumerate(order + order[::-1], 1):
        for i, arm in enumerate('ABBA', 1):
            add(group, i, *condition, arm)
    return rows


class ObservedLoss(Loss):
    def __init__(self, fault):
        super().__init__(fault)
        self.packets = {}
        self.conflicts = 0
        self.other = 0
        self.ended = False

    def discard(self, now, data):
        before = self.video
        removed = super().discard(now, data)
        if not self.ended and self.video != before:
            seq = int.from_bytes(data[2:4], 'big')
            if seq in self.packets:
                self.conflicts += 1
            elif removed:
                row = dict(burst=len(self.events), ordinal=self.events[-1]['removed'],
                           at_ms=round((now-self.start)*1000, 3),
                           requests=0, hits=0, misses=0, extended=0, first_ms=None,
                           first_age=None, first_hit=None, last_ms=None)
                self.packets[seq] = (now, row)
        return removed

    def record(self, now, seq, last, hit):
        if self.ended:
            return
        if seq not in self.packets:
            self.other += 1
            return
        dropped, row = self.packets[seq]
        elapsed = round((now-dropped)*1000, 3)
        age = (last - seq) & 65535 if last is not None else None
        if not row['requests']:
            row.update(first_ms=elapsed, first_age=age, first_hit=int(hit))
        row['requests'] += 1
        row['hits'] += int(hit)
        row['misses'] += int(not hit)
        row['extended'] += int(age is not None and 512 <= age < 1024)
        row['last_ms'] = elapsed

    def finish(self):
        self.ended = True
        return dict(conflicts=self.conflicts, other=self.other,
                    packets=[row for _, row in self.packets.values()])


class HistoryTrial(RepairTrial):
    def __init__(self, item):
        super().__init__(item['budget'], item['mode'], item['fault'])
        self.loss = ObservedLoss(item['fault'])
        self.history = int(item['history'])
        self.trace = None
        if (self.history, item['budget']) != CONFIGS[item['axis']][item['arm']]:
            raise ValueError('Inconsistent history trial')

    def install(self, pc, video, attach):
        # Never run in a gateway. One worker, one sender, before first RTP.
        from aiortc import rtcrtpsender
        from rtc_transport import TransportPolicy
        history = getattr(video, '_RTCRtpSender__rtp_history')
        if history or rtcrtpsender.RTP_HISTORY_SIZE != 512:
            raise RuntimeError('Not a new calibration worker')
        policy = TransportPolicy(trial='b3' if self.history == 1024 else '')
        if policy.history(rtcrtpsender, dedicated=True) != self.history:
            raise RuntimeError('History not configured')
        super().install(pc, video, attach)
        pacer = pc.video_pacer
        previous = video._retransmit

        async def observe(sequence_number):
            packet = history.get(sequence_number % self.history)
            self.loss.record(perf_counter(), sequence_number, pacer.last_seq,
                             packet is not None and packet.sequence_number == sequence_number)
            return await previous(sequence_number)

        pacer._hook(video, '_retransmit', observe)

    def end_sample(self):
        from aiortc import rtcrtpsender
        if rtcrtpsender.RTP_HISTORY_SIZE != self.history:
            raise RuntimeError('History changed during trial')
        self.trace = self.loss.finish()

    def report(self):
        if self.trace is None:
            raise ValueError('Unfinished history probe')
        return dict(super().report(), history=self.history, trace=self.trace)
