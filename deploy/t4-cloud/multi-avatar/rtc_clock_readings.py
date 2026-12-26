"""Isolated clock replay for the synthetic speech experiment only.

Map the two encoder grids to unit numbers. No absolute source stamps, media,
transport identifiers, signaling, machine names, or real sessions are retained.
"""
from hashlib import sha256
import json

import rtc_media_clock as clock
import rtc_speech_lab as speech


LOCK = 'avatar-engine-rtc-b4151-locked.csv'
PROBES = speech.PROBES
COUNTERS = ('errors', 'invalid', 'changed', 'overflow', 'missing')


def plan():
    return [dict(row, slot='J' + row['slot'][1:], axis='cadence') for row in speech.plan()]


def source(row):
    if row not in plan():
        raise ValueError('Unregistered cadence trial')
    return dict(row, slot='C' + row['slot'][1:], axis='decoded')


def fingerprint(card):
    text = json.dumps(card, sort_keys=True, allow_nan=False, separators=(',', ':'))
    return sha256(text.encode('ascii')).hexdigest()


def validate(card):
    if type(card) is not dict or set(card) != set(COUNTERS) | {'audio', 'video', 'limit'}:
        raise ValueError('Unexpected clock fields')
    if (any(not clock.whole(card[k], clock.LIMIT) for k in COUNTERS)
            or type(card['limit']) is not dict or set(card['limit']) != set(clock.KINDS)):
        raise ValueError('Clock counters')
    for kind in clock.KINDS:
        samples = card[kind]
        upper = card['limit'][kind]
        if (type(samples) is not list or not 1 <= len(samples) <= clock.LIMIT
                or not clock.whole(upper, clock.LIMIT) or not upper):
            raise ValueError('Clock range')
        for row in samples:
            if type(row) is not list or len(row) != (4 if kind == 'audio' else 5):
                raise ValueError('Clock shape')
            unit = row[0] if kind == 'audio' else row[3]
            if not clock.whole(unit, min(upper + 99, clock.LIMIT - 1)):
                raise ValueError('Unit range')
            if kind == 'audio':
                a, b = row[1:3]
                if (not instant(a) or not instant(b) or not -5 <= b-a < 1000
                        or row[3] is not None and not clock.whole(row[3], 1)):
                    raise ValueError('Audio sample')
            elif (not clock.whole(row[0], 1_000_000) or not clock.whole(row[1], 10_000_000)
                  or not instant(row[2]) or row[4] is not None and not instant(row[4])):
                raise ValueError('Video sample')


def instant(n):
    return clock.finite(n) and 0 <= n <= 120_000


def keep(raw, state):
    phase = clock.origins([state])
    out = {k: raw[k] for k in COUNTERS}
    out['limit'] = {k: state['clock_'+k+'_units'] for k in clock.KINDS}
    for kind, index in [('audio', 0), ('video', 3)]:
        rows = raw[kind]
        if type(rows) is not list or len(rows) > clock.LIMIT:
            raise ValueError('Clock input size')
        out[kind] = []
        for row in rows:
            if type(row) is not list or len(row) != (4 if kind == 'audio' else 5):
                raise ValueError('Raw sample')
            copy = list(row)
            copy[index] = clock.position(row[index], kind, phase)
            out[kind].append(copy)
    validate(out)
    return dict(readings=out, receipt=fingerprint(out))


def restore(record):
    if type(record) is not dict or set(record) != {'readings', 'receipt'}:
        raise ValueError('Missing cadence')
    card = record['readings']
    validate(card)
    if record['receipt'] != fingerprint(card):
        raise ValueError('Cadence receipt')
    state = dict(clock_bound=1, clock_faults=0)
    observed = {k:card[k] for k in COUNTERS}
    for kind, index in [('audio', 0), ('video', 3)]:
        state['clock_'+kind+'_units'] = card['limit'][kind]
        state['clock_'+kind+'_phase'] = 0
        observed[kind] = []
        for row in card[kind]:
            reconstructed = list(row)
            reconstructed[index] *= clock.KINDS[kind]
            observed[kind].append(reconstructed)
    return observed, state
