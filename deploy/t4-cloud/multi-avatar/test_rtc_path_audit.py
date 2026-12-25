"""Small fabricated observations. No browser or network."""
import unittest
from rtc_path_audit import confirm_probe,decision,pair,schedule,scenario


def blocked():
    return dict(label='direct',at=30000,direct=True,udp=None,live=True,media=0,speech=False,
                bindings=2,allocations=0,sink=72,frames=249,spent=5020,vote=None,
                turn=dict(allocations=1,permits=1,inbound=36,outbound=0,from_peer_bytes=0,
                          bindings=0,rejected=0,overflow=0),
                checks=[dict(tier=tier,ok=False,ms=2501,reason='timeout') for tier in (0,1)])


class ProofAuditTests(unittest.TestCase):
    def test_first_sample_fault_cannot_count_as_success(self):
        from rtc_path_audit import analyze
        packet=dict(digest='a'*64,start=8,elapsed=1,rc=1,
                    data=dict(legs=[dict(stage='receive')],sample_fault='audio_none'))
        entry=schedule()[0]
        row,legs,events=analyze(entry,packet)
        self.assertEqual((row['state'],row['reason'],row['sample_fault']),('failed','receive','audio_none'))
        self.assertEqual((legs,events),([],[]))
        packet['data']['sample_fault']='free text'
        self.assertEqual(analyze(entry,packet)[0]['sample_fault'],'unknown')
        packet.update(rc=0)
        row,legs,events=analyze(entry,packet)
        self.assertEqual((row['state'],row['reason']),('invalid','read_failure'))
        self.assertEqual((legs,events),([],[]))

    def test_failed_packet_must_also_match_its_slot_and_arm(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import csv
        import json
        from rtc_path_audit import inspect
        from rtc_lab_audit import MEDIA

        plan=schedule()
        first=plan[0]
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            lock=root/'order.csv'
            files={c.name:'d'*64 for c in Path(__file__).parent.glob('rtc_*.*')}
            files.update({f:'d'*64 for f in ('rtc_transport.py','rtc_transport.js','video_policy.py',
                          'encoder50.py','rtc_path_proof.js','rtc_path_proof.py')})
            files.update(MEDIA)
            with lock.open('w',encoding='utf8',newline='') as handle:
                writer=csv.DictWriter(handle,fieldnames=list(first))
                writer.writeheader()
                writer.writerows(plan)
            (root/'plan.json').write_text(json.dumps(dict(plan=plan,files=files)),encoding='utf8')
            result=root/(first['slot']+'.json')
            def failed(arm):
                data=dict(scenario=first['case'],arm=arm,error='TimeoutError')
                result.write_text(json.dumps(dict(slot=first['slot'],rc=1,data=data)),encoding='utf8')
            failed('A')
            self.assertEqual(inspect(lock,[root])[0][1]['rc'],1)
            failed('B')
            with self.assertRaisesRegex(ValueError,'identity'):
                inspect(lock,[root])

    def test_predeclared_cases(self):
        plans=schedule()
        self.assertEqual(len(plans),42)
        self.assertEqual(len({x['slot'] for x in plans}),42)
        self.assertEqual([x['slot'] for x in plans if x['group']=='control'],['P21','P42'])
        self.assertTrue(all(x['case']=='interrupt' and x['arm']=='B' for x in plans if x['group']=='control'))
        self.assertEqual([t.tier for t in scenario('alternate','A')],['tcp','direct','udp'])
        self.assertEqual([t.tier for t in scenario('alternate','B')],['tcp','udp'])
        with self.assertRaises(ValueError):
            scenario('interrupt','A')

    def test_checks_still_require_old_media_progress(self):
        def verify(**changes):
            return confirm_probe(dict(blocked(),**changes),'direct','binding','B',30000,True)
        self.assertEqual(verify()[0],None)
        for bad in [dict(frames=0),dict(live=False),dict(at=60000),dict(sink=0),dict(bindings=0),
                    dict(allocations=1),dict(vote=0),dict(checks=[]),dict(speech=True),dict(spent=100),
                    dict(turn=dict(blocked()['turn'],outbound=1))]:
            with self.assertRaises(ValueError):
                verify(**bad)
        for change in [dict(ms=200),dict(tier=1),dict(ok=True),dict(reason='confirmed')]:
            items=blocked()['checks']
            items[0].update(change)
            with self.assertRaises(ValueError):
                verify(checks=items)

    def test_real_udp_proof_required_before_switch(self):
        self.assertEqual(decision('alternate','A','direct'),(0,[]))
        self.assertEqual(decision('alternate','B','direct'),(1,[(0,'timeout'),(1,'confirmed')]))
        sample=blocked()
        sample['checks'][1].update(ok=True,reason='confirmed',ms=108)
        sample['turn'].update(bindings=1,permits=2,outbound=12,from_peer_bytes=1800)
        sample.update(vote=1,spent=2610,sink=32)
        self.assertEqual(confirm_probe(sample,'direct','alternate','B',30000,True)[0],1)
        for key in ('outbound','inbound','from_peer_bytes','bindings','permits'):
            bad=dict(sample,turn=dict(sample['turn'],**{key:0}))
            with self.assertRaises(ValueError):
                confirm_probe(bad,'direct','alternate','B',30000,True)
        with self.assertRaises(ValueError):
            confirm_probe(sample,'direct','alternate','B',30000,False)

    def test_paired_summary_excludes_partial_groups(self):
        rows=[dict(x,state='measured',gpu='g',browser='b',python='p',av='a',aioice='i',
                   aiortc='r',aiohttp='h',blocked=0,wait=0,probes=200,freezes=0,preserved=3,
                   dropped=0,switches=1,primary=49.9) for x in schedule()]
        rows[1]['state']='failed'
        rows[6]['browser']='changed'
        rows[12]['state']='missing'
        groups=list(pair(rows))
        self.assertEqual(len(groups),10)
        self.assertEqual([g['state'] for g in groups[:4]],['incomplete','different','paired','incomplete'])
        self.assertNotIn('wait_A',groups[0])
        self.assertEqual(groups[2]['preserved_B'],6)
        rows[2]['arm']='A'
        with self.assertRaises(ValueError):
            list(pair(rows))
