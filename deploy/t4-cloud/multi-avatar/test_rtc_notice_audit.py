import copy
import unittest

import rtc_notice_audit as audit


def accepted():
    reads = [dict(at=t-1,end=t,issues=[]) for t in range(4950,10000,400)]
    trace = [dict(event='start',at=0,samples=0)]
    for i,r in enumerate(reads):
        if i==3:
            trace.append(dict(event='extended',at=6000,samples=3))
        trace.append(dict(event='read',at=r['end'],samples=i,cost=1,
                          **(dict(delta=[1]*8,since=400) if i else {})))
    trace.append(dict(event='restored',at=10000,samples=len(reads)))
    return dict(reads=reads,trace=trace)


class NoticeAudit(unittest.TestCase):
    def test_separate_origins_and_sample_identity(self):
        x = accepted()
        self.assertEqual(audit.verify_reads(x),13)
        x['reads'][3]['end'] += 1
        self.assertEqual(audit.verify_reads(x),13)
        for field,value in [('at',0),('end',6200),('end',6952),('issues',['pair'])]:
            y = copy.deepcopy(x)
            y['reads'][5][field] = value
            with self.assertRaises(ValueError):
                audit.verify_reads(y)

    def test_no_credit_for_checking(self):
        report = dict(at=4951,end=4953,detail=dict(pair='in-progress'),issues=['pair'])
        trace = [dict(event='start',at=0,samples=0),
                 dict(event='reject',at=4953,cost=2,samples=0,reason='checking'),
                 dict(event='expire',at=6004,samples=0)]
        n = dict(trace=trace,reads=[report])
        self.assertEqual(audit.verify_reads(n),0)
        report['detail']['pair'] = 'succeeded'
        with self.assertRaises(ValueError):
            audit.verify_reads(n)

    def test_missing_duplicate_and_discontinuous_reports(self):
        for bad in ('stale','duplicate','missing','count','progress','interval','before'):
            n = accepted()
            if bad=='stale':
                n['trace'][-1]['at'] += 700
            elif bad=='duplicate':
                n['reads'].append(n['reads'][-1])
            elif bad=='missing':
                n['reads'].pop()
            elif bad=='count':
                n['trace'][-1]['samples'] = 999
            elif bad=='progress':
                n['trace'][-2]['delta'][6] = 0
            elif bad=='interval':
                n['trace'][-2]['since'] = 700
            else:
                n['trace'][4]['at'] = 5100
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                audit.verify_reads(n)

    def test_unbracketed_flags_remain_unknown(self):
        detail = dict(pair='in-progress',dtls='connected',nominated=True,peer='connected',ice='connected')
        report = dict(detail=detail,issues=['pair'],relay='tcp')
        samples = [dict(at=t,native=report,audio=dict(packetsReceived=i*50),
                        video=dict(packetsReceived=i*90,framesDecoded=i*42,freezeCount=i))
                   for i,t in enumerate([100,1100,2100])]
        r = dict(notice=dict(begin=300,reads=[dict(report,end=1300),dict(at=1550)]),
                 frames=[[1,0,0,0,0,100]],samples=samples)
        rows = list(audit.windows(dict(slot='W00'),r))
        self.assertEqual(len(rows),4)
        self.assertIsNone(rows[0]['decoded'])
        self.assertIsNone(rows[2]['audio_packets'])
        self.assertEqual(rows[1]['decoded'],84)
        self.assertEqual(rows[3]['audio_packets'],50)
        self.assertEqual(rows[3]['left'],1)
        self.assertEqual(rows[3]['right'],2)
        self.assertEqual(rows[3]['freezes'],1)
        self.assertEqual(rows[3]['conditions'],'pair')

    def test_blocks_require_all_slots_in_order(self):
        rows = [dict(r,retained=int(r['arm']=='B'),extended=int(r['arm']=='B'),reason='',
                     native_flags=0,read_flags=0,freezes=0,frozen_ms=0,submit_hz=48,concealed_ms=10)
                for r in audit.lab.plan()]
        groups = list(audit.groups(rows))
        self.assertEqual(len(groups),8)
        self.assertEqual([r['order'] for r in groups],['ABBA']*4+['BAAB']*4)
        self.assertEqual([r['a_requests'] for r in groups],[2]*8)
        for changed in [rows[1:],rows[:-1],rows[1:]+rows[:1],rows[:-1]+rows[:1]]:
            with self.assertRaises(ValueError):
                list(audit.groups(changed))

    def test_unconfirmed_or_reordered_release_rejected(self):
        with self.assertRaises(ValueError):
            audit.trail([])
        with self.assertRaises(ValueError):
            audit.trail([dict(stage='boot',sample=-1,elapsed_ms=0),
                         dict(stage='written',sample=14,elapsed_ms=1000)])

    def startup_source(self):
        rows = [dict(stage='media',elapsed_ms=1500+i*1000) for i in range(15)]
        samples = [dict(state='succeeded',rttMs=None,audio=dict(concealedSamples=48+i*96,packetsLost=0),
                        video=dict(freezeCount=0,packetsLost=0)) for i in range(15)]
        tx = [dict(rate_bytes=i*900000+9876) for i in range(15)]
        return dict(item=dict(slot='W00'),milestones=rows,
                    data=dict(mode='tcp',samples=samples,sender=tx))

    def test_first_three_intervals_exclude_initial_counters(self):
        source = self.startup_source()
        row = audit.startup(source)
        self.assertEqual(row['encoded_kbps_1'],7200.0)
        self.assertEqual(row['encoded_kbps_3'],7200.0)
        self.assertEqual(row['audio_added_ms'],6)
        self.assertEqual(row['audio_total_ms'],7)
        self.assertEqual(row['before_5900'],1)
        self.assertIsNone(row['first_stop_ms'])
        self.assertIsNone(row['peak_rtt_ms'])

    def test_reader_stop_uses_its_own_clock(self):
        source = self.startup_source()
        for ms in source['milestones']:
            ms['elapsed_ms'] += 1400
        p = dict(limit=65536,stops=1,points=[[624,140000,4000,136000,1,1,0,0,0]])
        source['data'].update(mode='weak',pressure=p)
        row = audit.startup(source)
        self.assertEqual(row['before_5900'],0)
        self.assertEqual(row['first_stop_ms'],624)
        self.assertEqual(row['first_queue_bytes'],136000)
        p['points'][0][3] -= 1
        with self.assertRaises(ValueError):
            audit.startup(source)

    def test_sender_clock_and_reset_guard(self):
        for which in ('time','bytes','audio'):
            s = self.startup_source()
            if which=='time':
                s['milestones'][1]['elapsed_ms'] = 1500
            elif which=='bytes':
                s['data']['sender'][2]['rate_bytes'] = 5
            else:
                s['data']['samples'][3]['audio']['concealedSamples'] = 0
            with self.assertRaises(ValueError):
                audit.startup(s)
