"""Read-only Opus/transport review of the local loopback, after the primary audit.

No server clocks are subtracted from browser clocks. Each observation pairs a
browser sample with the *following* sender snapshot. Differences of packet
counters indicate outstanding work, including control-pipe scheduling jitter,
and are not a clock or a direct measurement of the proxy queue.
"""
from rtc_lab_audit import count, number, require, write_csv

BASE = ('packetsReceived', 'totalSamplesReceived', 'concealedSamples',
        'silentConcealedSamples', 'jitterBufferEmittedCount')
OPTIONAL = ('concealmentEvents', 'insertedSamplesForDeceleration', 'removedSamplesForAcceleration')


def review(slot, data):
    rx, tx = data['samples'], data['sender']
    require(len(rx)==len(tx)==data['duration']+1 and len(rx)>1,'count')
    optional = [k for k in OPTIONAL if any(k in s['audio'] for s in rx)]
    fields = BASE + tuple(optional)
    timeline = []
    for i,(s,t) in enumerate(zip(rx,tx,strict=True)):
        a = s['audio']
        require(a['codec']=='audio/opus' and s['samePair'] is True and count(s['at']),'stream')
        require(a.get('sameStream',True) is True and a.get('clockRate',48000)==48000,'track')
        require(all(count(a.get(k)) for k in fields) and number(a.get('jitterBufferDelay')),'counter')
        require(all(count(t[k]) for k in ('tx_audio_total','rate_bytes','rate_current','rate_target')),
                'sender')
        if i:
            pa = rx[i-1]['audio']
            duration = s['at']-rx[i-1]['at']
            require(500<=duration<=1500,'cadence')
            require(all(a[k]>=pa[k] for k in fields) and a['jitterBufferDelay']>=pa['jitterBufferDelay'],
                    'reset')
            require(t['tx_audio_total']>=tx[i-1]['tx_audio_total'] and t['rate_bytes']>=tx[i-1]['rate_bytes'],
                    'sender_reset')
        else:
            pa, duration = {}, None
        diff = {k:a[k]-pa.get(k,0) for k in fields}
        require(diff['silentConcealedSamples']<=diff['concealedSamples']<=diff['totalSamplesReceived'],
                'breakdown')
        silent = diff['silentConcealedSamples']
        other = diff['concealedSamples']-silent
        interval = diff['jitterBufferEmittedCount']
        delay = a['jitterBufferDelay']-pa.get('jitterBufferDelay',0)
        outstanding = t['tx_audio_total']-a['packetsReceived']
        feedback = t.get('rate_feedback_us')
        row = dict(slot=slot,second=i,elapsed_ms=s['at']-rx[0]['at'],interval_ms=duration,
                   received=diff['totalSamplesReceived'],concealed=silent+other,silent=silent,other=other,
                   emitted=interval,buffer_ms=round(1000*delay/interval,3) if interval else None,
                   packet_delta=outstanding,feedback=int(feedback is not None),
                   target=t['rate_target'],current=t['rate_current'],
                   encoded=t['rate_bytes']-tx[i-1]['rate_bytes'] if i else t['rate_bytes'])
        row.update({k:diff[k] for k in optional})
        timeline.append(row)
    start, *later = timeline
    n = sum(r['concealed'] for r in later)
    received = sum(r['received'] for r in later)
    require(received>0 and n+start['concealed']==rx[-1]['audio']['concealedSamples'],'totals')
    feedback = tx[-1].get('rate_feedback_us')
    if feedback is not None:
        require(count(feedback) and count(tx[-1]['rate_first_us']),'feedback')
        require(all(t.get('rate_feedback_us',feedback)==feedback for t in tx)
                and [r['feedback'] for r in timeline]==sorted(r['feedback'] for r in timeline),'changes')
    peak = max(timeline,key=lambda x:x['packet_delta'])
    summary = dict(slot=slot,initial=start['concealed'],later=n,
                   first4=sum(r['concealed'] for r in later[:4]),tail=sum(r['concealed'] for r in later[4:]),
                   silent=sum(r['silent'] for r in later),other=sum(r['other'] for r in later),
                   received=received,percent=round(100*n/received,4),
                   peak_gap=peak['packet_delta'],peak_gap_second=peak['second'],
                   last_gap=timeline[-1]['packet_delta'],
                   buffer_peak_ms=max((r['buffer_ms'] for r in later if r['buffer_ms'] is not None),default=None),
                   feedback_after_ms=round((feedback-tx[-1]['rate_first_us'])/1000,3) if feedback is not None else None,
                   first4_bytes=sum(r['encoded'] for r in later[:4]))
    summary.update({k:sum(r[k] for r in later) for k in optional})
    return summary,timeline


def presentation(slot,data):
    """Keep element losses separate from inbound frames and callback cadence."""
    first,last = data['trace']['frames'][0],data['trace']['frames'][-1]
    metric = data['display']
    quality = data['totalVideoFrames']
    dropped = data['droppedVideoFrames']
    require(count(quality) and count(dropped) and quality>=last[5]>=first[5] and
            dropped>=last[6]>=first[6] and quality-last[5]>=dropped-last[6] and
            last[5]-first[5]==metric['total_delta'] and
            last[6]-first[6]==metric['dropped_delta'],'player')
    return dict(slot=slot,inbound_drops=data['samples'][-1]['video']['framesDropped'],
                player_total=quality,player_drops=dropped,initial=first[6],
                between=metric['dropped_delta'],after=dropped-last[6],
                callbacks=metric['callbacks'],submissions=metric['submissions'],
                without_callback=metric['submitted_without_callback'],
                refresh_gaps=metric['multi_with_refresh_gap'],
                rtp_excess=metric['rtp_excess'],rtp_unknown=metric['rtp_unknown'],
                long_intervals=metric['present_over120'])


def display_table(rows,records,dest):
    result = []
    for row in rows:
        slot = row['slot']
        if row['state'] not in ('measured','partial'):
            result.append(dict(slot=slot,state='skipped'))
            continue
        try:
            item = presentation(slot,records[slot]['data'])
            require(item['inbound_drops']==row['dropped'],'primary')
            result.append(dict(state='observed',**item))
        except (ValueError,KeyError,TypeError,IndexError,OverflowError) as exc:
            result.append(dict(slot=slot,state='invalid',reason=str(exc)[:48]))
    write_csv(dest/'presentation.csv',result)
    return result


def export(rows, records, dest):
    summaries, intervals = [], []
    for row in rows:
        slot = row['slot']
        if row['state'] not in ('measured','partial'):
            summaries.append(dict(slot=slot,state='skipped'))
            continue
        try:
            summary,timeline = review(slot,records[slot]['data'])
            require(round(summary['later']/48,2)==row['concealed_later_ms'],'primary')
        except (ValueError,KeyError,TypeError,IndexError,OverflowError) as exc:
            summaries.append(dict(slot=slot,state='invalid',reason=str(exc)[:48]))
            continue
        summaries.append(dict(slot=slot,state='observed',**{k:v for k,v in summary.items() if k!='slot'}))
        intervals.extend(timeline)
    write_csv(dest/'playout.csv',summaries)
    if intervals:
        write_csv(dest/'intervals.csv',intervals)
    return summaries,intervals


if __name__=='__main__':
    import argparse
    from pathlib import Path
    from rtc_lab_audit import audit, load_batches, schedule
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('locked',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('batches',type=Path,nargs='+')
    args = parser.parse_args()
    rows,pairs = audit(args.locked,args.batches,args.output)
    records,_ = load_batches(args.batches,schedule(args.locked))
    display_table(rows,records,args.output)
    summaries,intervals = export(rows,records,args.output)
    print(sum(r['state']=='paired' for r in pairs),'paired,',
          sum(r['state']=='observed' for r in summaries),'audio reports,',len(intervals),'samples')
