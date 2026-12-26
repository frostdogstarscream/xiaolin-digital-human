"""Best possible arrival times if each authorization covers a closed ordinal prefix."""
from bisect import bisect_right

import rtc_entry_pacing as pacing

SAMPLE_AT = 240
CAP = 400
CADENCES = (200, 240, 400)
DURATIONS = (0, 60, 180)


def checkpoint(tick, cadence):
    # The read starts after all callbacks strictly before it. Equal-millisecond
    # events are assigned to the next read; no assumed order within one tick.
    return SAMPLE_AT + max(0, (tick-SAMPLE_AT)//cadence+1)*cadence


def timeline(ticks, ms, cadence, delay, *, revoke=None):
    pacing.check(type(ms) is int and ms in pacing.PERIODS, 'packet')
    pacing.check(type(cadence) is int and cadence in CADENCES and
                 type(delay) is int and delay in DURATIONS, 'sample')
    pacing.check(revoke is None or type(revoke) is int and revoke >= 0, 'cut')
    pacing.check(len(ticks) <= pacing.DURATION//ms and
                 all(type(v) is int and v >= 0 for v in ticks)
                 and list(ticks)==sorted(ticks), 'arrival order')
    prev = -ms
    points = []
    for k, t in enumerate(ticks):
        start = checkpoint(t, cadence)
        grant = start + delay
        if revoke is not None and grant >= revoke:
            break
        due = max(grant, prev + 4*ms//5)
        # Count an arrival first in a tie. This is conservative for capacity.
        depth = (bisect_right(ticks,due)-k)*ms
        points.append((k, t, start, due, depth))
        prev = due
    return points


def observed(row):
    cut = row['cut']
    after = row['deliveries'][row['beforeCut']:]
    delta = [row['ticks'][k]-cut for k,t in after]
    return dict(delivered_after=len(after), captured_after=sum(v > 0 for v in delta),
                tied=sum(v == 0 for v in delta), newest_capture_ms=max(delta,default=None))


def bound(row, cadence, delay):
    pacing.check(row['scenario']=='flow' and row['period']==80 and not row['issues'], 'trial')
    ms, ticks = row['ms'], row['ticks']
    pacing.check(ms in pacing.PERIODS and len(ticks)==pacing.DURATION//ms, 'coverage')
    points=timeline(ticks,ms,cadence,delay)
    result=dict(packet_ms=ms,cadence_ms=cadence,read_ms=delay,
                first_lag_ms=points[0][3]-ticks[0],
                max_age_ms=max(due-t for _,t,_,due,_ in points),
                depth_ms=max(depth for *_,depth in points))
    # The schedule ignores jitter, slow consumers and timer overshoot. Discard
    # the entire position on any broken bound, even if both clips could end.
    if SAMPLE_AT+delay>CAP:
        result['result']='first_read'
    elif result['max_age_ms']>CAP or result['depth_ms']>CAP:
        result['result']='capacity'
    else:
        result['result']='timing_only'
        measured=pacing.segment(ms,[(i,t,due) for i,t,_,due,_ in points])
        reference=pacing.segment(ms,pacing.timing(ms,0,100))
        pacing.check(len(measured)==len(reference)==2 and
                     all(a[1]==b[1] for a,b in zip(measured,reference)), 'markers')
        for label, (end,_), (actual,_) in zip(('first','second'),reference,measured):
            k=end//ms-1
            pacing.check(actual==points[k][3], 'ordinal')
            result[label+'_clip_lag_ms']=actual-ticks[k]
    return result

def export(folder, target):
    import csv
    import json
    import rtc_entry_audit as audit
    flow, cuts = [], []
    for tag in ('dev','edge'):
        confirmed = audit.review(folder,tag)
        pacing.check(len(confirmed)==23, 'complete recording')
        for group in ('edges','main'):
            raw = json.loads((folder / f'{tag}-{group}.json').read_bytes())
            for i, row in enumerate(raw['rows']):
                origin = dict(device='4090' if tag=='edge' else tag, index=i)
                if group == 'edges':
                    pacing.check(not row['issues'], 'edge evidence')
                    observation = observed(row)
                    # After the modelled revocation, a read cannot succeed.
                    # Previously authorized callbacks may still drain later.
                    for q in CADENCES:
                        for wait in DURATIONS:
                            prefix = timeline(row['ticks'], row['ms'], q, wait, revoke=row['cut'])
                            pacing.check(all(t < row['cut'] and t < start for _,t,start,_,_ in prefix),
                                         'unseen ordinal')
                    cuts.append(dict(**origin,scenario=row['scenario'],**observation))
                elif row['period']==80:
                    for q in CADENCES:
                        for wait in DURATIONS:
                            flow.append(dict(**origin,**bound(row,q,wait)))
    pacing.check(len(cuts)==16 and len(flow)==108, 'positions')
    target.mkdir()
    for file, rows in (('edges',cuts), ('estimates',flow)):
        names=list(dict.fromkeys(k for r in rows for k in r))
        with (target/(file+'.csv')).open('x',encoding='utf8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=names,lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)
    return flow, cuts
