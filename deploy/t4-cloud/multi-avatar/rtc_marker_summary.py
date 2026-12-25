"""Count 140 ms crossings on consecutive frames, without exporting packet metadata."""
from collections import Counter
from math import isfinite
from statistics import median

from rtc_marker_intervals import NAMES

DELTA = ('queue', 'shaping', 'post_write', 'post_receive')
REJECTED = ('skipped_callback', 'missing', 'source_jump', 'reordered', 'sequence_change')
LIMIT = 140


def duration(x, signed=False):
    if type(x) not in (float, int) or not isfinite(x) or (x < 0 and not signed):
        raise ValueError('interval')
    return x


def summarize(rows):
    """Describe one measured receiver trace. Do not combine unrelated sessions.

    The first crossing on a long presentation interval is a descriptive
    observation. A short interval on the next clock may shrink a previous gap.
    Neither the stage nor the number of intervals identifies independent freezes.
    """
    if not rows:
        raise ValueError('empty')
    session = rows[0]['slot']
    previous = None
    count = Counter()
    details = []
    for row in rows:
        frame, steps = row['frame'], row['steps']
        if (session != row['slot'] or type(frame) is not int or type(steps) is not int
                or steps < 1 or frame < steps or (previous is not None and frame != previous + steps)):
            raise ValueError('order')
        previous = frame
        status = row['status']
        present = duration(row['present_ms'])
        large = int(present >= LIMIT)
        if (type(row['large']) is not int or row['large'] != large or
                (status == 'skipped_callback') != (steps != 1)):
            raise ValueError('presentation')
        count['pairs'] += 1
        count['large'] += large
        if status in REJECTED:
            count[status] += 1
            count[status + '_large'] += large
            continue
        if status != 'measured' or row['sequence_gaps'] != 0 or row['late'] != 0:
            raise ValueError('status')
        points = [duration(row[key + '_ms']) for key in NAMES]
        for a, b, field in zip(points, points[1:], DELTA):
            delta = duration(row[field + '_delta_ms'], signed=True)
            if abs(b - a - delta) > .0011:
                raise ValueError('delta')
        count['measured'] += 1
        flags = [x >= LIMIT for x in points]
        for flag, name in zip(flags, NAMES):
            count[name + '_large'] += int(flag)
        if not large:
            count['shorter_at_end'] += int(any(flags))
            continue
        for field in ('queue_tail_ms', 'shape_tail_ms'):
            duration(row[field])
        if type(row['pauses']) is not int or row['pauses'] < 0:
            raise ValueError('pause count')
        first = NAMES[flags.index(True)]
        shrank = int(any(a and not b for a, b in zip(flags, flags[1:])))
        count['measured_large'] += 1
        count[first + '_first'] += 1
        count['recrossed'] += shrank
        count['with_pause'] += int(row['pauses'] > 0)
        details.append(dict(frame=frame, first=first, recrossed=shrank,
                            **{k: row[k] for k in [*(n + '_ms' for n in NAMES),
                               *(n + '_delta_ms' for n in DELTA), 'pauses',
                               'queue_tail_ms', 'shape_tail_ms']}))

    keys = ['pairs', 'large', 'measured', 'measured_large',
            'recrossed', 'shorter_at_end', 'with_pause', *REJECTED,
            *(s + '_large' for s in (*REJECTED, *NAMES)), *(s + '_first' for s in NAMES)]
    totals = {k: count[k] for k in keys}
    for suffix in [*(n + '_ms' for n in NAMES), *(n + '_delta_ms' for n in DELTA)]:
        values = [row[suffix] for row in details]
        totals['large_median_' + suffix] = round(median(values), 4) if values else None
    return totals, details
