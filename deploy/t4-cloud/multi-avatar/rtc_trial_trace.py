"""Sanitized, session-local RTC observations for the isolated B3 runner."""


def frame_rows(trace):
    """One entry per video frame callback, not a claim of physical display."""
    previous = None
    for frame in trace:
        n, present, received, decode, display = frame
        row = dict(frame=n, presentation_ms=present, received_ms=received,
                   decode_ms=decode, display_ms=display)
        if previous and n > previous[0]:
            row['skipped'] = n-previous[0]-1
            row['present_gap_ms'] = present-previous[1]
            if received is not None and previous[2] is not None:
                row['receive_gap_ms'] = received-previous[2]
        previous = frame
        yield row


def media_delta(stats, previous):
    # Validation JSONL is cumulative within a trial. Never borrow rows
    # from another run when the bounded log has rotated.
    if not previous:
        return stats
    if stats[:len(previous)] == previous:
        return stats[len(previous):]
    for n in range(min(len(previous), len(stats)), 0, -1):
        if previous[-n:] == stats[:n]:
            return stats[n:]
    raise ValueError('Lost window boundary')


def selected_relay(samples, key, port, start, end):
    if type(port) is not int or not 1 <= port <= 65535:
        return []
    result = []
    for s in samples:
        if s.get('key') != key or not start <= s['ms'] <= end:
            continue
        socket = s.get('udp', {}).get(str(port))
        if socket is not None:
            queue, drops = socket
            result.append(dict(ms=s['ms'], relay_rx_bytes=queue, kernel_drops=drops))
    return result


def network_summary(tcp, relay):
    def peak(samples, key):
        return max((s[key] for s in samples if key in s), default=None)
    return dict(tcp_samples=len(tcp),tcp_queue_peak=peak(tcp,'queue'),
                tcp_unwritten_peak=peak(tcp,'notsent'),tcp_rtt_peak=peak(tcp,'rtt'),
                tcp_retrans_bytes=peak(tcp,'bytes_retrans'),
                tcp_receiver_limited_ms=peak(tcp,'rwnd_limited'),
                relay_samples=len(relay),relay_rx_peak=peak(relay,'relay_rx_bytes'),
                kernel_drops_peak=peak(relay,'kernel_drops'))


def attributed_flow(samples, wires):
    """Keep only a single new socket whose TCP payload matches the scoped link.

    A last snapshot can precede close or include data stranded in the proxy's
    receive queue. A small mismatch is expected. A missing counter stays unknown.
    """
    if len(wires)!=1 or not wires[0].get('closed'):
        return [], 'no_closed_proxy'
    received=wires[0].get('read',0)
    if received<262144:
        return [], 'insufficient_traffic'
    if any(x.get('ambiguous') for x in samples):
        return [], 'multiple_candidates'
    rows=[dict(ms=x['ms'],**x['tcp']) for x in samples if x.get('tcp')]
    if len(rows)<4:
        return [], 'insufficient_samples'
    if len({(x.get('flow'),x.get('since')) for x in rows})!=1 or not rows[0].get('flow'):
        return [], 'flow_changed'
    # ss can omit the ack field before the connection sends any data.
    # Reject holes after transfer starts. Never synthesize a zero ACK.
    while rows and 'bytes_acked' not in rows[0] and not rows[0].get('bytes_sent'):
        rows.pop(0)
    if len(rows)<4:
        return [], 'insufficient_samples'
    if any('bytes_acked' not in x for x in rows):
        return [], 'missing_ack'
    if any(b['ms']<=a['ms'] or b['bytes_acked']<a['bytes_acked'] for a,b in zip(rows,rows[1:])):
        return [], 'counter_reset'
    if (not .90*received<=rows[-1]['bytes_acked']<=1.10*received or
            rows[-1]['bytes_acked']-rows[0]['bytes_acked']<received*.65):
        return [], 'byte_mismatch'
    return rows, 'consistent'


def incidents(windows):
    for i, row in enumerate(windows, 1):
        flags = []
        for k in ('freezeCount','video_lost','audio_lost','framesDropped','recover_stream',
                  'reconnect_idle','refresh_requested'):
            if row.get(k,0)>0:
                flags.append(k)
        for stream in ('audio', 'video', 'rtx'):
            for kind in ('gaps', 'late', 'errors', 'cancelled'):
                field = f'tx_{stream}_{kind}'
                if row.get(field, 0) > 0:
                    flags.append(field)
        if row.get('framesDecoded') == 0:
            flags.append('decode_stall')
        if row.get('present_gap_ms',0) >= 120:
            flags.append('presentation')
        if row.get('receive_gap_ms',0) >= 140:
            flags.append('reception')
        if flags:
            yield dict(row, window=row.get('window', i), reasons='|'.join(flags))
