import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from rtc_lab_audit import (group_summary,link_check,load_batches,mark,MEDIA,
                           path_check,schedule)


LOCK = Path(__file__).resolve().parents[3]/'docs/avatar-engine-rtc-b433-locked.csv'


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.rx = dict(samePair=True,remoteLoop=True,protocol='udp',ice='connected',
                       nominated=True,dtls='connected',state='succeeded',connected=True,
                       local='relay',relay='tcp')
        self.run_data = dict(route='tcp',peer_loop=True,bound_loop=True,status='connected',
                            samples=[self.rx],turn=dict(allocations=1,permits=2,bindings=1,
                            inbound=1,outbound=1,from_peer_bytes=50,rejected=0,overflow=0))

    def test_different_candidate(self):
        self.assertEqual(path_check(self.run_data,'tcp'),0)
        for key,value in [('samePair',False),('relay','udp'),('protocol','tcp'),('nominated',False),
                          ('local','host'),('dtls','disconnected'),('ice','failed'),('remoteLoop',False)]:
            altered = dict(self.run_data,samples=[self.rx,{**self.rx,key:value}])
            with self.subTest(key=key),self.assertRaises(ValueError):
                path_check(altered,'tcp')

    def test_checking_needs_verification(self):
        sample = dict(self.rx,state='in-progress',connected=False)
        self.assertEqual(path_check(dict(self.run_data,samples=[sample,self.rx]),'tcp'),1)
        with self.assertRaisesRegex(ValueError,'unverified'):
            path_check(dict(self.run_data,samples=[sample]),'tcp')

    def test_relay_requires_traffic(self):
        for k in ('inbound','outbound','bindings'):
            altered = dict(self.run_data,turn={**self.run_data['turn'],k:0})
            with self.assertRaisesRegex(ValueError,'relay_evidence'):
                path_check(altered,'tcp')

    def test_direct(self):
        self.run_data.update(route='direct',samples=[dict(self.rx,local='prflx',relay=None)])
        with self.assertRaisesRegex(ValueError,'unexpected_relay'):
            path_check(self.run_data,'direct')
        del self.run_data['turn']
        self.assertEqual(path_check(self.run_data,'direct'),0)
        with self.assertRaises(ValueError):
            path_check(dict(self.run_data,bound_loop=False),'direct')

    def test_counterfactual_network(self):
        link = dict(profile='weak',shaped=True,closed=True,timer='credit16-v1',
                    drained=55,written=55,read=61,pauses=3,longest_hold_ms=318)
        pressure = dict(limit=65536,readout=61,inbound=70,overflow=0,invalid=0,
                        high=2000,stops=4,stopped_ms=17,pending=1,missing=0)
        r = dict(duration=20,link=link,pressure=pressure)
        self.assertEqual(link_check(r,'weak')['pauses'],3)
        for target,change in [('link',dict(pauses=2)),('link',dict(profile='rate_only')),
                              ('pressure',dict(invalid=1)),('pressure',dict(readout=60))]:
            with self.subTest(field=change),self.assertRaises(ValueError):
                link_check({**r,target:{**r[target],**change}},'weak')
        with self.assertRaises(ValueError):
            link_check(r,'tcp')


class LockedTests(unittest.TestCase):
    def setUp(self):
        self.plans = schedule(LOCK)
        self.dir = TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.base = Path(self.dir.name)
        names = ('rtc_lab.py','rtc_lab_receiver.cjs','rtc_lab_turn.py','rtc_transport.py',
                 'encoder50.py','video_policy.py','rtc_trial_link.py','rtc_clock_sender.py',
                 'rtc_display_probe.cjs','rtc_media_clock.cjs','rtc_trial_pressure.py')
        self.manifest = dict(files={**dict.fromkeys(names,'f'*64),**MEDIA},
                             plan=[[p['slot'],p['mode'],p['config'],int(p['seconds'])] for p in self.plans[:4]])
        self.write()

    def write(self):
        (self.base/'plan.json').write_text(json.dumps(self.manifest),encoding='utf8')

    def test_failed_and_absent(self):
        one = dict(rc=1,slot='L01',data=dict(stage='clock'))
        (self.base/'L01.json').write_text(json.dumps(one),encoding='utf8')
        runs,keys = load_batches([self.base],self.plans)
        slots = [mark(p,runs.get(p['slot']),keys.get(p['slot'])) for p in self.plans]
        self.assertEqual([r['state'] for r in slots],['failed']+['missing']*47)
        self.assertTrue(all(g['state']=='incomplete' for g in group_summary(slots)))
        with self.assertRaisesRegex(ValueError,'order'):
            load_batches([self.base,self.base],self.plans)

    def test_incorrect_plan_or_hash(self):
        self.manifest['files']['card.mp4'] = '1'*64
        self.write()
        with self.assertRaisesRegex(ValueError,'material'):
            load_batches([self.base],self.plans)
        self.manifest['files'].update(MEDIA)
        self.manifest['plan'][0][-1] += 1
        self.write()
        with self.assertRaisesRegex(ValueError,'manifest'):
            load_batches([self.base],self.plans)

    def test_no_gap_or_wrong_record(self):
        (self.base/'L02.json').write_text('{}',encoding='utf8')
        with self.assertRaisesRegex(ValueError,'unexpected'):
            load_batches([self.base],self.plans)
        (self.base/'L01.json').write_text('{"slot":"L03"}',encoding='utf8')
        with self.assertRaisesRegex(ValueError,'identity'):
            load_batches([self.base],self.plans)

    def test_no_inference_from_incomplete_or_changed_worker(self):
        items = [dict(p,state='measured',recipe='one',browser='same',python='same',aiortc='same',
                      av='same',gpu='same',submit_hz=i) for i,p in zip((45,49,48,47),self.plans)]
        result = group_summary(items)[0]
        self.assertEqual((result['state'],result['submit_hz_delta']),('paired',2.5))
        items[-1]['recipe'] = 'two'
        self.assertEqual(group_summary(items)[0]['state'],'different')
        items[-1]['state'] = 'partial'
        self.assertNotIn('submit_hz_delta',group_summary(items)[0])
        with self.assertRaisesRegex(ValueError,'schedule'):
            group_summary(items[:3])

    def test_other_gpu_never_counts(self):
        record = dict(rc=0,data={},gpu=['Laptop',0,20000])
        row = mark(self.plans[0],record,('one','two'))
        self.assertEqual((row['state'],row['reason']),('invalid','hardware'))
