"""Check bitstream observations as well as advertised browser support."""
import argparse
import json
from pathlib import Path
import re

from rtc_efficiency_summary import screen,write
from rtc_encode_summary import number
from rtc_h264_probe import CASES,INDICATORS


def accepts(caps,profile):
    """Only a prerequisite for a separate trial, never proof of 1080p50 capability."""
    if (profile not in ('Main','High') or caps.get('mode')!=1
            or not re.fullmatch(r'\d+(?:\.\d+){3}',str(caps.get('browser')))):
        return False
    def supported(key):
        rows=caps.get(key)
        if not isinstance(rows,list) or not rows:
            return set()
        allowed=set()
        for row in rows:
            if not isinstance(row,dict):
                return set()
            code=str(row.get('profile'))
            if not re.fullmatch(r'[0-9a-f]{6}',code):
                return set()
            if (int(code[:2],16)==INDICATORS[profile] and code[2:4]=='00'
                    and row.get('asymmetry') is True):
                allowed.add(code)
        return allowed
    return bool(supported('capable') & supported('offered'))


def summarize_profile(data,profile,reverse,caps):
    if profile not in CASES or not accepts(caps,CASES[profile][0]):
        raise ValueError('No matching browser profile')
    target,kbps,preset=CASES[profile]
    rows,report=screen(data,profile,reverse,kbps)
    for clean,row in zip(rows,data['pairs'],strict=True):
        idc=INDICATORS['Baseline' if clean['arm']=='A' else target]
        clean.update(profile_idc=number(row,'profile_idc',idc,idc,True),level_idc=number(row,'level_idc',42,42,True),
                     sequence_headers=number(row,'sequence_headers',int(clean['i']==0),clean['nals'],True))
    report.update(browser=caps['browser'],encoding=target,preset=preset,rate_kbps=kbps)
    return rows,report


def export(source,dest,profile,caps,reverse=False):
    rows,report=summarize_profile(json.loads(source.read_bytes()),profile,reverse,caps)
    return write(rows,report,dest)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('dest',type=Path)
    parser.add_argument('profile',choices=tuple(CASES))
    parser.add_argument('capabilities',type=Path)
    parser.add_argument('--reverse',action='store_true')
    a=parser.parse_args()
    print(export(a.source,a.dest,a.profile,json.loads(a.capabilities.read_bytes()),a.reverse)['issues'])
