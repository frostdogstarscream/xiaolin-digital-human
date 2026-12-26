"""First-interval queue signal on a private 50 Hz loopback calibration stream.

These bounds were fitted to B4.132. The client numbers are observations,
never an authoritative request to change an encoder or a route.
"""
START = 8_000_000


def integer(row, key):
    v = row[key]
    if type(v) is not int or not 0 <= v <= 2**53 - 1:
        raise ValueError('Expected a monotone integer counter')
    return v


def change(before, after, key):
    diff = integer(after, key) - integer(before, key)
    if diff < 0:
        raise ValueError('Counter reset')
    return diff


def signal(first, second, tx0, tx1):
    """Classify just one interval. Do not guess when any evidence is absent."""
    try:
        for rx in (first, second):
            if (rx['state'] not in ('succeeded', 'in-progress')
                    or rx['connected'] is not (rx['state'] == 'succeeded')
                    or rx['samePair'] is not True or
                    rx['nominated'] is not True or rx['remoteLoop'] is not True or
                    rx['dtls'] != 'connected' or rx['ice'] not in ('connected', 'completed')
                    or rx['protocol'] != 'udp'
                    or rx['local'] != 'relay' or rx['relay'] != 'tcp'):
                return dict(reason='route')
        # The selected pair can be rechecked while both DTLS and ICE remain
        # connected. Require a success in this pair of samples, on the same
        # nominated path, as well as the lab's server-side tuple checks.
        if not first['connected'] and not second['connected']:
            return dict(reason='unconfirmed')
        for rx, tx in ((first, tx0), (second, tx1)):
            video, audio = rx['video'], rx['audio']
            if (video['codec'] != 'video/H264' or audio['codec'] != 'audio/opus'
                    or (video['frameWidth'], video['frameHeight']) != (1080, 1920)
                    or not integer(video, 'framesDecoded') or not integer(audio, 'packetsReceived')):
                return dict(reason='media')
            if (any(integer(video, k) for k in ('packetsLost', 'nackCount', 'pliCount'))
                    or integer(audio, 'packetsLost') or integer(tx, 'tx_rtx_total')
                    or integer(tx, 'tx_audio_errors') or integer(tx, 'tx_video_errors')):
                return dict(reason='loss')
            if (integer(tx, 'rate_updates') or integer(tx, 'rate_errors')
                    or integer(tx, 'rate_current') != START or integer(tx, 'rate_target') != START):
                return dict(reason='feedback')
        dt = change(first, second, 'at')
        if not 900 <= dt <= 1100 or not 45 <= integer(tx1, 'rate_encoded') <= 70:
            return dict(reason='window')
        rx_a = change(first['audio'], second['audio'], 'packetsReceived')
        tx_a = change(tx0, tx1, 'tx_audio_total')
        rx_v = change(first['video'], second['video'], 'packetsReceived')
        tx_v = change(tx0, tx1, 'tx_video_total')
        bps = 8000 * change(first['video'], second['video'], 'bytesReceived') // dt
        encoded = 8000 * change(tx0, tx1, 'rate_bytes') // dt
        stats = dict(span_ms=dt, rx_audio=rx_a, tx_audio=tx_a,
                     rx_video=rx_v, tx_video=tx_v, receive_bps=bps, encoded_bps=encoded)
        if not (43 <= tx_a <= 56 and 40 <= change(tx0, tx1, 'rate_encoded') <= 60
                and 25 <= rx_a <= 56 and 200 <= rx_v <= 1600 and 200 <= tx_v <= 1600):
            return dict(reason='cadence', **stats)
        if not (tx_a - rx_a >= 6 and tx_v - rx_v >= 96
                and 4_800_000 <= bps <= 6_300_000 and encoded-bps >= 900_000):
            return dict(reason='stable', **stats)
        return dict(reason='backlog', **stats)
    except (KeyError, TypeError, ValueError, OverflowError):
        return dict(reason='invalid')
