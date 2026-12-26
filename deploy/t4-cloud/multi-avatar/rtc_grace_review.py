"""Recheck the original time bounds, trial order, track cuts and browser identity."""
import csv
import hashlib
import json
import re
from pathlib import Path

SEALS = {
    'rtc_transport.js': '95fdcfe44b788495817c8fb402427c3f63766450b5e6933cf8afa4a367c4246b',
    'rtc_media_grace.cjs': 'e0e354c279a64a706c0585e367270011a8569fb7ff3ec902508d15b8cc9040e7',
    'rtc_grace_local.py': '76349b913efed5437bb27e7766f85430faac5f98b7a9b5586d72b1890f6c5693',
    'rtc_grace_local.cjs': 'e2ac0351db08672dcbbbe707e963d2ee96b17ab133a8d17297abc48a94ce6e9c',
}
CASES = ('flow', 'blink', 'audio', 'video', 'both', 'late', 'held')
PUBLIC = 'phase index scenario arm length physical cut audio video frames reads strikes expired after_cut_ms valid'.split()


def verify_files(here):
    for name, digest in SEALS.items():
        root = here.parents[2]/'avatar-2d/experiments/qwen-realtime-v2' if name=='rtc_transport.js' else here
        if hashlib.sha256((root/name).read_bytes()).hexdigest()!=digest:
            raise ValueError('source')


def inspect(row, i, case, arm, checker):
    if set(row) != set(PUBLIC).difference(('phase','after_cut_ms')).union(('edge',)):
        raise ValueError('keys')
    if type(row['index']) is not int or (row['index'],row['scenario'],row['arm'])!=(i,case,arm):
        raise ValueError('schedule')
    if not re.fullmatch(r'\d+\.\d+\.\d+\.\d+', row['edge']):
        raise ValueError('version')
    if type(row['valid']) is not bool or row['valid'] is not checker(row):
        raise ValueError('verdict')
    if type(row['length']) is not int or row['length']!={'flow':10000,'held':12100,'blink':4000}.get(case,8000):
        raise ValueError('duration')
    if row['valid'] and arm=='B' and case in ('flow','held','late') and row['reads']<3:
        raise ValueError('evidence')
    return row['valid']


def audit(root, phase, checker):
    if phase not in ('pilot','main'):
        raise ValueError('phase')
    versions = set()
    rows = []
    orders = ('AB','BA') if phase=='pilot' else ('ABBA','BAAB')
    plan = [(c,a) for j,c in enumerate(CASES) for a in orders[j%2]]
    if {p.name for p in root.glob('*.json')}!={f'M{i:03}.json' for i in range(len(plan))}:
        raise ValueError('scope')
    for i,(case,arm) in enumerate(plan):
        r = json.loads((root/f'M{i:03}.json').read_bytes())
        inspect(r,i,case,arm,checker)
        versions.add(r.pop('edge'))
        delta = r['expired']-r['cut'] if r['expired'] is not None and r['cut'] is not None else None
        rows.append(dict(phase=phase,after_cut_ms=delta,**r))
    if len(versions)!=1:
        raise ValueError('mixed')
    return versions.pop(), rows


def export(pilot, main, dest, checker):
    version, checks = audit(pilot,'pilot',checker)
    if not all(r['valid'] for r in checks):
        raise ValueError('pilot')
    current, rows = audit(main,'main',checker)
    if current!=version:
        raise ValueError('browser')
    with dest.open('x',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=PUBLIC,lineterminator='\n')
        writer.writeheader()
        writer.writerows(checks+rows)
    return rows


if __name__=='__main__':
    import argparse
    verify_files(Path(__file__).resolve().parent)
    from rtc_grace_local import checked
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pilot',type=Path)
    parser.add_argument('main',type=Path)
    parser.add_argument('dest',type=Path)
    args=parser.parse_args()
    result=export(args.pilot,args.main,args.dest,checked)
    print('main',sum(r['valid'] for r in result),'of',len(result))
