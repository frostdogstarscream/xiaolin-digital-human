"""Audit backpressure at the private test reader. No inference about dropped packets."""
from rtc_trial_pressure import LIMITS, MAX_POINTS


COLUMNS=('elapsed_ms','inbound','readout','buffered','paused','stops','packets','missing','late')


def validate(item,wire,streams,limit):
    keys=('limit','high','inbound','readout','stops','stopped_ms','longest_ms','pending',
          'first_gap_ms','missing','invalid','overflow')
    counts={k:item.get(k) for k in keys}
    if any(type(v) is not int or v<0 or v>10**10 for k,v in counts.items()
           if not (k=='first_gap_ms' and v is None)):
        raise ValueError('Invalid reader counters')
    if (limit not in LIMITS or item['limit']!=limit or item['pending']>1 or item['invalid']
            or item['overflow'] or item['pending']>item['stops']
            or item['stopped_ms']<item['longest_ms']
            or (item['first_gap_ms'] is not None)!=bool(item['missing'])
            or not 0<item['readout']==wire['read']<=item['inbound']
            or item['inbound']-item['readout']>item['high']
            or bool(item['stops'])!=(item['high']>2*limit)
            or not streams or sum(s['missing'] for s in streams)>item['missing']):
        raise ValueError('Inconsistent reader counters')
    points=item.get('points')
    if not isinstance(points,list) or not 0<len(points)<=MAX_POINTS:
        raise ValueError('Missing reader samples')
    last=[0]*len(COLUMNS)
    rows=[]
    for values in points:
        if (not isinstance(values,list) or len(values)!=len(COLUMNS)
                or any(type(v) is not int or v<0 or v>10**10 for v in values)
                or any(values[i]<last[i] for i in (0,1,2,5,6,7,8))):
            raise ValueError('Invalid reader sample')
        ms,received,read,buffered,paused,stops,packets,missing,late=values
        if (received>item['inbound'] or read>item['readout'] or received-read!=buffered
                or buffered>item['high'] or paused>1 or stops>item['stops'] or late>packets
                or missing>item['missing'] or stops-last[5]!=int(paused>last[4])
                or (paused and buffered<=limit) or (not paused and buffered>2*limit)):
            raise ValueError('Invalid buffer state')
        rows.append(dict(zip(COLUMNS,values)))
        last=values
    first_gap=next((v['elapsed_ms'] for v in rows if v['missing']),None)
    first_pause=next((v['elapsed_ms'] for v in rows if v['stops']),None)
    if (first_gap!=item['first_gap_ms'] or last[4]!=item['pending']
            or last[5]!=item['stops'] or last[7]!=item['missing']):
        raise ValueError('Incomplete reader history')
    counts['first_pause_ms']=first_pause
    return {'reader_'+k:v for k,v in counts.items()},rows


def add_pressure(tables,row,attempt,slot,run):
    if 'reader_limit' not in slot and 'pressure' not in attempt:
        return
    samples=tables.setdefault('pressure',[])
    try:
        limit=int(slot['reader_limit'])
        if (slot['mode'] not in ('calibrated','calibrated_rate')
                or attempt['variant']!='b4slice' or slot['config']!='b4slice'
                or limit!=LIMITS[{'A':0,'B':1}[slot['arm']]]
                or slot['reader_probe']!=attempt['reader_probe']
                or not (len(attempt['pressure'])==len(attempt['streams'])==len(attempt['wires'])==1)):
            raise ValueError('Unknown pressure configuration')
        summary,points=validate(attempt['pressure'][0],attempt['wires'][0],attempt['streams'][0],limit)
    except (TypeError,KeyError,ValueError,IndexError,AttributeError):
        if row['status']=='ok':
            row['status']='pressure_review'
        row['reader_verified']=0
        return
    row.update(reader_verified=1,**summary)
    samples.extend(dict(run=run,**point) for point in points)
