"""Pair the actual median and P95 turns with their own clocks, never add percentiles."""
from collections import defaultdict
from math import isfinite
from statistics import median

FIELDS = ('tail_to_stop_ms', 'stop_to_created_ms', 'created_to_pcm_ms',
          'pcm_to_play_ms', 'notice_to_sound_ms', 'remainder_ms')
MODES = ('probe', 'ordinary', 'relay', 'relay_tcp', 'calibrated', 'calibrated_rate',
         'idle', 'dialogue', 'barge', 'long', 'edge', 'phrases', 'onset', 'reconnect')


def paired_tail(turns):
    """Use the full matched stages for a rank, or the mean of two central records.

    Stable ties retain original run order. Callers split preflight from primary
    before grouping and must preserve each recorded attempt's original verdict.
    """
    groups, seen = defaultdict(list), set()
    for turn in turns:
        arm, mode = turn['arm'], turn['mode']
        key = turn['run'], turn['turn']
        if key in seen or arm not in ('A', 'B') or mode not in MODES:
            raise ValueError('identity')
        seen.add(key)
        for f in ('first_ms', *FIELDS):
            value = turn[f]
            if type(value) not in (float, int) or not isfinite(value) or (value < 0 and f != 'remainder_ms'):
                raise ValueError('time')
        if abs(turn['first_ms'] - sum(turn[f] for f in FIELDS)) > .005:
            raise ValueError('clock reconciliation')
        groups[(mode, arm)].append(turn)

    rows = []
    for (mode, arm), group in sorted(groups.items()):
        seq = sorted(group, key=lambda t: t['first_ms'])
        n = len(seq)
        nearest = (95*n + 99)//100 - 1
        center = [seq[(n-1)//2], seq[n//2]]
        for rank, items in [('median', center), ('p95', [seq[nearest]]), ('max', [seq[-1]])]:
            row = dict(mode=mode, arm=arm, count=n, rank=rank)
            for field in ('first_ms', *FIELDS):
                row[field] = round(median(t[field] for t in items), 4)
            rows.append(row)
    return rows
