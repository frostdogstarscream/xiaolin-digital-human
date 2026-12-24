"""Evidence for the opt-in, verified Main 4.2 test. No SDP or frames exported."""
import hashlib
import json
from rtc_voice_experiment import audit


def classify(case, stats, server):
    metrics = stats if isinstance(stats,dict) else {}
    trial = server if isinstance(server,dict) else {}
    wanted = case=='main'
    allowed = ('4d002a',) if wanted else ('42002a','42e02a')
    profiles = ('4d001f','4d002a') if wanted else ('42001f','42e01f','42002a','42e02a')
    result = 'ok'
    if case not in ('main','baseline','fallback'):
        raise ValueError('Unknown H.264 experiment')
    def numeric(obj, name, minimum, maximum):
        v=obj.get(name)
        return v if type(v) is int and minimum<=v<=maximum else None
    def safe(obj, name, values):
        v=obj.get(name)
        return v if isinstance(v,str) and v in values else None
    profile = safe(metrics,'answer',('42002a','42e02a','4d002a'))
    received = safe(metrics,'received',('42001f','42e01f','42002a','42e02a','4d001f','4d002a'))
    pt = numeric(metrics,'pt',96,127)
    decoded = numeric(metrics,'decoded',1,20000)
    keys = numeric(metrics,'keyFrames',1,20000)
    status = safe(trial,'status',('client','format','encoder','bound','unsupported','pending'))
    headers = numeric(trial,'headers',0,20000)
    failures = numeric(trial,'failures',0,20000)
    target = numeric(trial,'target',1,6800000)
    if (profile not in allowed or (metrics.get('received') is not None and received not in profiles)
            or pt is None or metrics.get('repaired') is not True or numeric(metrics,'mode',1,1)!=1):
        result = 'negotiation'
    elif (metrics.get('width')!=1080 or metrics.get('height')!=1920 or not decoded or not keys or keys>decoded):
        result = 'decode'
    elif wanted and (status!='bound' or not headers or failures!=0 or not target):
        result = 'encoder'
    elif case=='baseline' and server is not None:
        result = 'trial_on_control'
    elif case=='fallback' and (status!='client' or headers!=0 or failures!=0 or trial.get('target') is not None):
        result = 'unsafe_fallback'
    return dict(encoding_case=case, encoding_check=result, encoding_answer=profile, encoding_inbound=received,
                encoding_pt=pt, encoding_decoded=decoded, encoding_keys=keys,
                encoding_status=status, encoding_headers=headers, encoding_errors=failures, encoding_target=target,
                encoding_rtx=metrics.get('repaired') is True,
                decoder_name=safe(metrics,'decoder',('FFmpeg','OpenH264','external','libwebrtc','unspecified')),
                decoder_efficient=metrics['efficient'] if type(metrics.get('efficient')) is bool else None)


def check_decode(report, expected):
    # Independently validate the raw observations, not a pass flag from JavaScript.
    def valid(n):
        return type(n) in (int,float) and 0<=n<60000
    if (report.get('sha256')!=expected or report.get('codec')!='avc1.4d402a' or
            (report.get('width'),report.get('height'),report.get('fps'))!=(1080,1920,50)
            or len(report.get('rounds',[]))!=3 or not report.get('browser')):
        raise ValueError('Unverified Main fixture')
    for i,r in enumerate(report['rounds']):
        if (r.get('frames')!=250 or type(r.get('wrong')) is not int or r['wrong']!=0
                or not valid(r.get('elapsedMs')) or r['elapsedMs']<=0
                or (not i and (r.get('mode')!='capacity' or r['elapsedMs']>5000))
                or (i and (r.get('mode')!='realtime' or not 4960<=r['elapsedMs']<=5100
                    or not valid(r.get('p95Ms')) or r['p95Ms']>20
                    or not valid(r.get('maxMs')) or not r['p95Ms']<=r['maxMs']<=100
                    or type(r.get('late')) is not int or not 0<=r['late']<=2))):
            raise ValueError('Decoder timing did not qualify')


def audit_main(source, slots):
    digests = {key:hashlib.sha256((source/file).read_bytes()).hexdigest()
               for key,file in [('harness','port.cjs'),('fixture','fixture.json'),
                                ('client','sealed/rtc_main_client.cjs'),('decode','sealed/rtc_main_decode.cjs')]}
    records = [json.loads(x) for x in (source/'ab.jsonl').read_bytes().splitlines()]
    tables = audit(source,slots,'WLAN')
    for w,p,run in zip(records,slots,tables['runs'],strict=True):
        if any(p.get(k)!=v or w.get(k)!=v for k,v in digests.items()):
            raise ValueError('Unregistered browser harness')
        proof = w['proof']
        check_decode(proof,digests['fixture'])
        case = p['case']
        expected = {'main':'b4main','baseline':'b4slice','fallback':'b4compat'}[case]
        if w.get('variant')!=expected:
            raise ValueError('Wrong encoding trial')
        result = w.get('result',{})
        if result and proof['browser']!=result.get('browser'):
            raise ValueError('Client changed after preflight')
        run.update(classify(case,result.get('codecSample'),result.get('mainTelemetry')))
        if run['status']=='ok' and run['encoding_check']!='ok':
            run['status']='encoding_review'
    return tables
