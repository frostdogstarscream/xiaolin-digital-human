"""Recompute whole-frame and fixed central-patch metrics on the silent card."""
from math import ceil
from statistics import median

from rtc_lab_audit import count, number, require, write_csv


def quantile(items,fraction):
    return sorted(items)[ceil(fraction*len(items))-1]


def validate(data,order,*,variant=None,offset=0):
    from rtc_grid_variants import options
    require(data.get('variant')==variant and data.get('offset',0)==offset and offset in (0,125) and
            (order!='AA' or variant is None),'variant')
    rate_b = options(variant)[0] if variant is not None else 6_800_000
    require(order in ('AA','AB','BA') and data['order']==order and len(data['rows'])==500,'order')
    arms = 'BA' if order=='BA' else 'AB'
    for i,row in enumerate(data['rows']):
        arm = arms[i%2]
        rate = rate_b if order!='AA' and arm=='B' else 8_000_000
        require(count(row['i']) and row['i']==i//2 and row['arm']==arm and row['rate']==rate,'pair')
        require(count(row['idr']) and row['idr']==int((i//2)%100==0),'idr')
        require(all(count(row[k]) and 0<row[k]<10_000_000 for k in ('bytes','us')),'missing')
        require(all(number(row[k]) and row[k]<=lim for k,lim in
                    [('uv',255),('psnr',120),('center',120),('ssim',1),('center_ssim',1)]),'metric')
    return sorted(data['rows'],key=lambda r:(r['i'],r['arm']))


def assess(data,order,*,variant=None,offset=0):
    ordered = validate(data,order,variant=variant,offset=offset)
    problems, segments = [], []
    for n in (50,250):
        a,b = ordered[:2*n:2],ordered[1:2*n:2]
        item = dict(order=order,frames=n)
        for name,side in [('A',a),('B',b)]:
            item['bytes_'+name] = sum(r['bytes'] for r in side)
            item['peak_'+name] = max(r['bytes'] for r in side)
            item['encode_us_'+name] = quantile([r['us'] for r in side],.95)
        delta = 100*(item['bytes_B']/item['bytes_A']-1)
        item['percent'] = round(delta,4)
        for field in ('uv','psnr','center','ssim','center_ssim'):
            diff = [y[field]-x[field] for x,y in zip(a,b,strict=True)]
            item[field] = round(median(diff),8)
            if field in ('psnr','center'):
                item[field+'_p05'] = round(quantile(diff,.05),6)
                if item[field]<-.25 or item[field+'_p05']< -1.5:
                    problems.append(str(n)+'_'+field)
            if 'ssim' in field and item[field]<-.00025:
                problems.append(str(n)+'_'+field)
        if item['uv']>.025:
            problems.append(str(n)+'_chroma')
        if order!='AA':
            if delta>(-10 if n==250 else -5):
                problems.append(str(n)+'_volume')
            if item['peak_B']>1.1*item['peak_A']:
                problems.append(str(n)+'_peak')
        elif any({k:v for k,v in x.items() if k not in ('arm','us')}!=
                 {k:v for k,v in y.items() if k not in ('arm','us')} for x,y in zip(a,b,strict=True)):
            problems.append(str(n)+'_repeatability')
        if n==250 and max(item['encode_us_A'],item['encode_us_B'])>=10000:
            problems.append('encode_p95')
        segments.append(item)
    return segments,problems


def export(records,dest):
    require([x['slot'] for x in records]==['AA','AB','BA'],'sequence')
    samples,table = [],[]
    seen = set()
    for record in records:
        name,load,free = record['gpu']
        data,order = record['data'],record['slot']
        require(record['rc']==record['stderr']==0 and 'RTX 4090' in name and count(load) and load<=25
                and count(free) and free>=8192,'hardware')
        seen.add((name,data['av'],data['opencv']))
        metrics,issues = assess(data,order)
        table.extend(dict(**r,issues=','.join(issues)) for r in metrics)
        samples.extend(dict(order=order,**r) for r in data['rows'])
    require(len(seen)==1,'changed')
    dest.mkdir(exist_ok=False)
    write_csv(dest/'paired.csv',samples)
    write_csv(dest/'comparison.csv',table)
    return table
