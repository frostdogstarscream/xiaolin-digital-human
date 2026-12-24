import csv
import json
from pathlib import Path
import tempfile
import unittest

from rtc_review import build, collect, number, read


class Review(unittest.TestCase):
    docs = Path(__file__).resolve().parents[3] / 'docs'

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.out = Path(td.name)
        self.fixture = self.out / 'rtc-b43'
        self.fixture.mkdir()
        for what in ('runs','turns'):
            self.save(what,read(self.docs/'rtc-b43',what))
        path = self.docs/'rtc-b43'/'strict.json'
        (self.fixture/path.name).write_bytes(path.read_bytes())

    def save(self,what,rows):
        dst = self.fixture/('avatar-engine-rtc-'+what+'.csv')
        with dst.open('w',encoding='utf8',newline='') as f:
            writer = csv.DictWriter(f,fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    def test_first_ten_without_frames(self):
        keys = ['41','42','43','43-special','44','44-pause','45','46','47','48']
        dest = self.out/'html'
        self.assertEqual(build(self.docs,dest,stages=keys),dict(
            stages=10,attempts=324,questions=1163,contrasts=13))
        source = (dest/'index.html').read_text(encoding='utf8')
        doc = json.loads(source.split('const data=',1)[1].split(';\n',1)[0])
        self.assertFalse(doc["frames"])
        rows = [row for stage in doc['stages'] for row in stage["runs"]]
        self.assertEqual(sum(r["status"]=="ok" for r in rows),287)
        self.assertTrue(all(not {"run","material","site","utc","prompt","test"}.intersection(r) for r in rows))
        self.assertEqual(sum(t["firstMs"]>=3000 for r in rows for t in r["answers"]),29)
        loss = next(r for r in rows if r['slot']=='R19')
        self.assertIsNone(loss['freeze_ms'])
        self.assertEqual(loss['window_freeze_ms'],18395)
        self.assertFalse(next(r for r in rows if r['slot']=='M33')['model_seen'])
        pair = next(c for c in doc["stages"][2]['strict'] if c['mode']=='calibrated')
        self.assertEqual([pair["results"][arm]['p95'] for arm in 'AB'],[3689,3049])

    def test_modified_summary_rejected(self):
        dst = self.fixture/'strict.json'
        raw = json.loads(dst.read_bytes())
        raw["ordinary"]["results"]["A"]["n"] -= 1
        dst.write_text(json.dumps(raw),encoding="utf8")
        with self.assertRaisesRegex(ValueError,"no longer matches"):
            collect(self.fixture,"43",set())

    def test_turn_without_attachment_and_reordered_turns(self):
        turns = read(self.fixture,'turns')
        self.save('turns',turns+[dict(turns[-1],run='missing')])
        with self.assertRaisesRegex(ValueError,'Unassigned'):
            collect(self.fixture,"43",set())
        self.save('turns',turns[1:2]+turns[:1]+turns[2:])
        with self.assertRaisesRegex(ValueError,'Turn count'):
            collect(self.fixture,"43",set())

    def test_untrusted_keys_and_out_of_scope_trials(self):
        rows = read(self.fixture,'runs')
        for k,v in [('mode','<script>'),('entry','6444'),('protocol','</script>'),
                    ('slot',rows[1]['slot']),('model','other'),('model',''),('parallel','1')]:
            with self.subTest(field=k):
                self.save('runs',[{**rows[0],k:v}]+rows[1:])
                with self.assertRaises(ValueError):
                    collect(self.fixture,"43",set())

    def test_missing_not_zero_and_finite(self):
        for bad in ('nan','+Inf','-Inf',False,-1):
            with self.assertRaises(ValueError):
                number(bad)
        self.assertEqual(number('0'),0)
        self.assertIsNone(number(''))

    def test_ambiguous_checks_rejected(self):
        key = read(self.fixture,'runs')[0]['run']
        for checks in ([dict(run=key,reason='')],[dict(run=key,reason='')]*2):
            self.save('checks',checks)
            with self.assertRaisesRegex(ValueError,"check"):
                collect(self.fixture,"43",set())

    def test_output_is_new_and_batches_are_unique(self):
        for stages in ([],['43','43'],['../../../outside']):
            with self.assertRaises(ValueError):
                build(self.docs,self.out/'nop',stages=stages)
        count = build(self.docs,self.out/'new',stages=['43'],with_frames=True)
        self.assertEqual(count["attempts"],48)
        self.assertTrue((self.out/'new'/'B43.html').exists())
        with self.assertRaises(FileExistsError):
            build(self.docs,self.out/'new',stages=['43'])

    def test_overlap_between_trials(self):
        ids=set()
        collect(self.fixture,"43",ids)
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            collect(self.fixture,"43",ids)


if __name__=='__main__':
    unittest.main()
