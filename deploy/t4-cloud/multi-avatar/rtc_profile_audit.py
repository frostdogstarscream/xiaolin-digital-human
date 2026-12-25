"""Separate H.264 verification on the loopback. Never qualify from a requested flag."""
import csv
import json
from pathlib import Path

from rtc_grid_variants import options
from rtc_lab_codec import FIXTURE
from rtc_lab_audit import (MODES, count, export_tables, group_summary, load_batches, mark, require, summarize)
from rtc_lab_playout import display_table, export, presentation, review
from rtc_main_audit import check_decode, classify


def recipe(config):
    if config in ('baseline','fallback'):
        return config,None,8_000_000
    if config=='main':
        return 'main',None,6_800_000
    return 'main',config,options(config)[0]


def jobs(candidate):
    require(recipe(candidate)[0]=='main','candidate')
    order = MODES+tuple(reversed(MODES))
    for i in range(4*len(order)):
        arm = 'ABBA'[i%4]
        mode = order[i//4]
        yield dict(slot=f'C{i+1:02}',group=str(i//4+1),position=str(i%4+1),
                   mode=mode,seconds='14' if mode in MODES[:3] else '20',
                   arm=arm,config='baseline' if arm=='A' else candidate)


def schedule(path,candidate):
    with path.open(encoding='utf8',newline='') as stream:
        rows=list(csv.DictReader(stream))
    require(rows==list(jobs(candidate)),'locked')
    return rows


def verify_codec(data,config):
    case,variant,initial = recipe(config)
    capture,settings,answer = data['codecSample'],data['encoding'],data['video_answer']
    require((settings['case'],settings['variant'],settings['binds'])==(case,variant,1),'profile')
    proof=data['proof']
    check_decode(proof,FIXTURE)
    require(proof['browser']==data['browser'],'browser')
    encoding=classify(case,capture,settings['trial'])
    require(encoding['encoding_check']=='ok','codec_'+encoding['encoding_check'])
    require(answer['pt']==capture['pt'] and answer['profile']==capture['answer']
            and count(answer['rtx']) and 96<=answer['rtx']<=127 and answer['rtx']!=answer['pt'],'answer')
    for sample,tx in zip(data['samples'],data['sender'],strict=True):
        v,a = sample['video'],sample['audio']
        require(v['sameStream'] is a['sameStream'] is True and v['clockRate']==90000
                and a['clockRate']==48000 and v['pt']==answer['pt'],'stream')
        require(all(count(a[k]) for k in ('concealmentEvents','removedSamplesForAcceleration',
                                         'insertedSamplesForDeceleration')),'opus_stats')
        require(tx['rate_start']==tx['rate_open']==tx['rate_codec']==initial,'start_rate')
        if case=='main':
            require(0<tx['rate_target']<=initial and 0<tx['rate_current']<=initial,'cap')
    if case=='main':
        require(encoding['encoding_target']<=initial,'cap')
    require(capture['decoded']>=data['samples'][-1]['video']['framesDecoded'],'counter')
    return encoding


def evaluate(data,plan):
    encoding=verify_codec(data,plan['config'])
    initial=recipe(plan['config'])[2]
    row=summarize(data,dict(plan,config='slice'),initial_bps=initial)
    audio,_=review(plan['slot'],data)
    element=presentation(plan['slot'],data)
    require(round(audio['later']/48,2)==row['concealed_later_ms'],'audio')
    row.update(encoding,player_drops=element['player_drops'],player_between=element['between'],
               peak_gap=audio['peak_gap'],first4=audio['first4'],first4_bytes=audio['first4_bytes'],
               audio_events=audio['concealmentEvents'],accelerated=audio['removedSamplesForAcceleration'],
               prolonged=audio['insertedSamplesForDeceleration'])
    return row


def inspect(plans,folders):
    for folder in folders:
        files=json.loads((folder/'plan.json').read_bytes())['files']
        require(files.get('fixture.json')==FIXTURE and
                {'rtc_lab_codec.py','rtc_grid_variants.py','rtc_lab_decode.cjs','rtc_main_client.cjs',
                 'rtc_main_decode.cjs'}<=set(files),'proof_files')
    records,hashes=load_batches(folders,plans)
    rows=[mark(plan,records.get(plan['slot']),hashes.get(plan['slot']),reviewer=evaluate) for plan in plans]
    return rows,records


def supplement(plans,rows):
    """One whole repeat per unpaired group, after every primary slot has a record."""
    require(len(rows)==len(plans)==48 and all(
        r['state'] in ('measured','partial','failed','invalid') and
        all(r.get(k)==v for k,v in p.items()) for p,r in zip(plans,rows)),'primary')
    require(len({r['recipe'] for r in rows})==1,'primary_recipe')
    failed={pair['group'] for pair in group_summary(rows) if pair['state']!='paired'}
    return [dict(p,slot='S'+p['slot'][1:]) for p in plans if p['group'] in failed]


def audit_supplement(path,candidate,primary,lock,folders,dest):
    plans=schedule(path,candidate)
    original,_=inspect(plans,primary)
    extra=supplement(plans,original)
    with lock.open(encoding='utf8',newline='') as stream:
        require(extra and list(csv.DictReader(stream))==extra,'supplement')
    rows,records=inspect(extra,folders)
    require(all(r.get('recipe',original[0]['recipe'])==original[0]['recipe']
                for r in rows),'supplement_recipe')
    return tables(rows,records,dest)


def audit(path,candidate,folders,dest):
    rows,records=inspect(schedule(path,candidate),folders)
    return tables(rows,records,dest)


def tables(rows,records,dest):
    rows,pairs=export_tables(rows,records,dest)
    display_table(rows,records,dest)
    export(rows,records,dest)
    return rows,pairs


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('lock',type=Path)
    parser.add_argument('candidate')
    parser.add_argument('dest',type=Path)
    parser.add_argument('batches',type=Path,nargs='+')
    opt=parser.parse_args()
    rows,pairs=audit(opt.lock,opt.candidate,opt.batches,opt.dest)
    print(sum(r['state']=='measured' for r in rows),'measured,',
          sum(r['state']=='paired' for r in pairs),'pairs')
