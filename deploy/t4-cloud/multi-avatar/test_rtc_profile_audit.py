import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

from rtc_lab_audit import write_csv
from rtc_lab_codec import FIXTURE,verify_fixture
from rtc_profile_audit import jobs,schedule,supplement,verify_codec


def fixture():
    proof=dict(sha256=FIXTURE,codec='avc1.4d402a',width=1080,height=1920,fps=50,browser='test',
               rounds=[dict(mode=mode,frames=250,wrong=0,elapsedMs=4990,p95Ms=2,maxMs=5,late=0)
                       for mode in ['capacity','realtime','realtime']])
    return dict(encoding=dict(case='main',variant=None,binds=1,
                              trial=dict(status='bound',headers=2,failures=0,target=6800000)),
                codecSample=dict(pt=117,answer='4d002a',received='4d001f',mode=1,repaired=True,
                                 width=1080,height=1920,decoded=97,keyFrames=2),
                video_answer=dict(pt=117,rtx=118,profile='4d002a'),proof=proof,browser='test',
                samples=[dict(video=dict(sameStream=True,clockRate=90000,pt=117,framesDecoded=97),
                              audio=dict(sameStream=True,clockRate=48000,concealmentEvents=0,
                                         removedSamplesForAcceleration=40,insertedSamplesForDeceleration=9))],
                sender=[dict(rate_start=6800000,rate_open=6800000,rate_codec=6800000,
                             rate_target=6800000,rate_current=6800000)])


class VerifyTests(unittest.TestCase):
    def test_proof_binds_to_browser_and_codec(self):
        self.assertEqual(verify_codec(fixture(),'main')['encoding_check'],'ok')
        for key,value in [('browser','other'),('sha256','unknown'),('width',720)]:
            case=fixture()
            case['proof'][key]=value
            with self.assertRaises(ValueError):
                verify_codec(case,'main')
        case=fixture()
        case['proof']['rounds'][2]['late']=3
        with self.assertRaises(ValueError):
            verify_codec(case,'main')

    def test_binding_not_a_request(self):
        for k,extra in [('encoding',dict(binds=0)),('encoding',dict(variant='P4Q68')),
                        ('codecSample',dict(decoded=30)),('video_answer',dict(pt=103)),
                        ('video_answer',dict(profile='42002a')),('video_answer',dict(rtx=117))]:
            sample=fixture()
            sample[k].update(extra)
            with self.assertRaises(ValueError):
                verify_codec(sample,'main')

    def test_stream_and_cap(self):
        for k,changes in [('audio',dict(sameStream=False)),('audio',dict(clockRate=16000)),
                          ('video',dict(pt=103)),('sender',dict(rate_current=6800001)),
                          ('sender',dict(rate_codec=8000000))]:
            rec=fixture()
            target=rec['sender'][0] if k=='sender' else rec['samples'][0][k]
            target.update(changes)
            with self.assertRaises(ValueError):
                verify_codec(rec,'main')
        with self.assertRaises(ValueError):
            verify_codec(fixture(),'P4S53')

    def test_fixture_and_registered_order(self):
        with TemporaryDirectory() as folder:
            f=Path(folder)/'fixture.json'
            f.write_text('{}')
            with self.assertRaises(ValueError):
                verify_fixture(f)
            lock=Path(folder)/'lock.csv'
            write_csv(lock,list(jobs('main')))
            self.assertEqual(len(schedule(lock,'main')),48)
            with self.assertRaises(ValueError):
                schedule(lock,'P4Q68')
            with self.assertRaises(ValueError):
                list(jobs('baseline'))

    def test_repeat_whole_incomplete_group_once(self):
        plans=list(jobs('main'))
        measured=dict(state='measured',recipe='frozen',browser='B',python='P',aiortc='R',av='V',gpu='G')
        rows=[dict(p,**measured) for p in plans]
        self.assertEqual(supplement(plans,rows),[])
        for i in [9,11,37]:
            rows[i]['state']='failed'
        rows[16]['browser']='other'
        repeats=supplement(plans,rows)
        expected=[*range(9,13),*range(17,21),*range(37,41)]
        self.assertEqual(repeats,[dict(plans[i-1],slot=f'S{i:02}') for i in expected])
        self.assertEqual(rows[9]['state'],'failed')
        for bad in [dict(state='missing'),dict(mode='weak'),dict(recipe='other'),dict(slot='S10')]:
            changed=list(rows)
            changed[9]=dict(changed[9],**bad)
            with self.assertRaises(ValueError):
                supplement(plans,changed)
        with self.assertRaises(ValueError):
            supplement(plans,rows[:-1])
