"""Small offline fixtures for the self-contained, numeric-only review page."""
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from rtc_loop_review import (batch,build,equal_reports,fields,number,restore,
                             route_batch,windows)


class ReviewAudit(unittest.TestCase):
    def test_archive_is_never_an_arbitrary_extractor(self):
        with TemporaryDirectory() as base:
            temp=Path(base)
            for i,name in enumerate(['run01/plan.json','run02/P01.json','extra03/S11.json',
                    'run01/../outside.json','C:/outside.json','run01\\S01.json',
                    'run01/secret.json','../run01/R01.json','run01/X00.json','run00/L000.json',
                    'RUN01/PLAN.JSON']):
                archive=temp/'data.zip'
                with ZipFile(archive,'w') as z:
                    z.writestr(name,'{}')
                # ZipFile normalizes backslashes on Windows while writing.
                # Put a literal backslash in a foreign member name.
                if '\\' in name:
                    archive.write_bytes(archive.read_bytes().replace(b'run01/S01',b'run01\\S01'))
                if i<3:
                    [folder]=restore(archive,temp/str(i))
                    self.assertEqual((folder/Path(name).name).read_bytes(),b'{}')
                else:
                    with self.assertRaisesRegex(ValueError,'entry'):
                        restore(archive,temp/str(i))
            self.assertFalse((temp/'outside.json').exists())

    def test_replay_requires_the_exact_csv_set_and_values(self):
        with TemporaryDirectory() as base:
            temp=Path(base)
            a,b=temp/'before',temp/'after'
            a.mkdir()
            b.mkdir()
            (a/'runs.csv').write_bytes(b'a,b\r\n1,2\r\n')
            with self.assertRaisesRegex(ValueError,'tables'):
                equal_reports(a,b)
            (b/'runs.csv').write_bytes(b'a,b\n1,2\n')
            equal_reports(a,b)
            (b/'runs.csv').write_bytes(b'a,b\n1,3\n')
            with self.assertRaisesRegex(ValueError,'difference'):
                equal_reports(a,b)

    def test_never_convert_missing_values_to_zero_or_copy_untrusted_text(self):
        for v in (None,True,False,'','NaN','inf',[],{},'x','<script>'):
            with self.assertRaises((TypeError,ValueError)):
                number(v)
        self.assertEqual(fields(dict(ms='-2.8',sample='0',metadata='ignore'),'ms sample'),
                         dict(ms=-2.8,sample=0))

    def test_no_active_content_from_data_and_no_output_replacement(self):
        with TemporaryDirectory() as t:
            page=Path(t)/'test.html'
            ref={'profile':Path('archive')}
            with patch('rtc_loop_review.batch',return_value=[{'label':'</script><img src=x>'}]):
                build(Path(t),ref,page)
                body=page.read_text(encoding='utf8')
                self.assertIn("connect-src 'none'",body)
                self.assertNotIn('</script><img src=x>',body)
                self.assertNotIn('__LOOP_RECORDS__',body)
                with self.assertRaises(FileExistsError):
                    build(Path(t),ref,page)

    def test_initial_concealment_is_not_later_concealment(self):
        samples=[]
        intervals=[]
        record=[]
        for i in (0,1):
            v=dict(framesDecoded=1+48*i,framesDropped=2*i,
                   freezeCount=i,totalFreezesDuration=.301*i)
            a=dict(concealedSamples=480+96*i)
            record.append(dict(at=i*1000,audio=a,video=v))
            samples.append(dict(at=i*1000,second=i,decoded=v['framesDecoded'],dropped=2*i,
                         freezes=i,frozen_ms=301*i,concealed=a['concealedSamples'],target=5000000,
                         current=4000000,audio_loss=0,video_loss=0))
            intervals.append(dict(second=i,silent=48,other=48 if i else 432,packet_delta=3,
                                  buffer_ms='10.2' if i else ''))
        totals=dict(seconds='1',freezes=1,frozen_ms=301,dropped=2,concealed_later_ms=2)
        def result():
            return windows(dict(samples=record),totals,samples,intervals)
        w=result()
        self.assertEqual([r['concealed'] for r in w],[480,96])
        self.assertIsNone(w[0]['buffer_ms'])
        self.assertEqual(w[1]['decoded'],48)
        totals['concealed_later_ms']=12
        with self.assertRaisesRegex(ValueError,'totals'):
            result()
        samples[1]['dropped']=0
        with self.assertRaisesRegex(ValueError,'counters'):
            result()

    def test_route_skip_bad_rows_without_losing_the_failure(self):
        import rtc_route_audit
        docs=Path(__file__).resolve().parents[3]/'docs'
        view=route_batch(docs,'origin')
        self.assertEqual(len(view),len(rtc_route_audit.schedule()))
        failed=next(r for r in view if r['slot']=='R08')
        self.assertEqual(failed['state'],'failed')
        self.assertNotIn('wait',failed)
        self.assertNotIn('legs',failed)
        self.assertNotIn('browser',json.dumps(view))
        self.assertEqual([r['wait'] for r in view if r['case']=='binding'],[11032,11017])

    def test_duplicate_slot_cannot_be_silently_coalesced(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            with (root/'runs.csv').open('w',encoding='utf8',newline='') as f:
                csv.writer(f).writerows([['slot'],['C01'],['C01']])
            with self.assertRaisesRegex(ValueError,'duplicate_slot'):
                batch('profile',root,root/'unused.zip')
