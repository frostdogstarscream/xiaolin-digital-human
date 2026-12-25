"""Predeclared screening order and independent shifted-card checks."""
from rtc_grid_audit import assess
from rtc_grid_variants import VARIANTS,BUFFERS
from rtc_lab_audit import require, count, write_csv


def cases(variants,stage):
    require(stage in ('scan','confirm','shift'),'stage')
    group = BUFFERS if variants and variants[0] in BUFFERS else VARIANTS
    require(variants and variants==[k for k in group if k in variants],'variants')
    if stage=='scan':
        require(variants==list(group),'complete_scan')
    checks = {'scan':[('AB',0)], 'confirm':[('BA',0)], 'shift':[('AB',125),('BA',125)]}
    return [(f'{name}{order}{offset}',name,order,offset)
            for name in variants for order,offset in checks[stage]]


def review(records,variants,stage):
    slots = cases(variants,stage)
    require([r['slot'] for r in records]==[c[0] for c in slots],'order')
    frames, results = [],[]
    candidates = set(variants)
    anchor = None
    for rec,(slot,name,order,offset) in zip(records,slots,strict=True):
        card,use,free = rec['gpu']
        require('RTX 4090' in card and count(use) and use<=25 and count(free) and free>=8192,'gpu')
        base = dict(slot=slot,variant=name,order=order,offset=offset)
        if rec['rc'] or rec['stderr']:
            candidates.discard(name)
            results.append(dict(**base,issues='worker'))
            continue
        data = rec['data']
        require(data['av']=='16.1.0' and data['opencv']=='4.13.0','dependencies')
        segments,issues = assess(data,order,variant=name,offset=offset)
        ref = [{k:v for k,v in row.items() if k!='us'} for row in data['rows'] if row['arm']=='A']
        if anchor is None:
            anchor = ref
        require(ref==anchor,'reference_changed')
        if offset==0:
            require(segments[-1]['bytes_A']==5125097,'card_changed')
        if issues:
            candidates.discard(name)
        for seg in segments:
            item = dict(base)
            item.update(seg,issues=','.join(issues))
            results.append(item)
        frames.extend(dict(base,**row) for row in data['rows'])
    return [k for k in variants if k in candidates],results,frames


def rank(rows,candidates):
    """Lower worst combined byte cost, then better P05, then lower encoder time."""
    def score(name):
        matches = [r for r in rows if r['variant']==name and r['frames']==250]
        require(len(matches)==4 and {(r['order'],r['offset']) for r in matches}==
                {('AB',0),('BA',0),('AB',125),('BA',125)} and
                all(not r['issues'] for r in matches),'not_qualified')
        return (max(r['bytes_B'] for r in matches),-min(r['psnr_p05'] for r in matches),
                max(r['encode_us_B'] for r in matches),name)
    return sorted(candidates,key=score)


def export(records,variants,stage,dest):
    selected,results,frames = review(records,variants,stage)
    dest.mkdir(exist_ok=False)
    write_csv(dest/'comparison.csv',results)
    if frames:
        write_csv(dest/'frames.csv',frames)
    return selected,results
