import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import rtc_grace_review as v


class Evidence(unittest.TestCase):
    def fill(self, base, name):
        directory = base/name
        directory.mkdir()
        count = 0
        for n, case in enumerate(v.CASES):
            layout = ('AB','BA') if name=='pilot' else ('ABBA','BAAB')
            for arm in layout[n%2]:
                form = dict.fromkeys(v.PUBLIC, None)
                form.pop('phase')
                form.pop('after_cut_ms')
                form.update(index=count,arm=arm,scenario=case,edge='145.2.3.4',reads=6,
                            length={'held':12100,'blink':4000,'flow':10000}.get(case,8000),valid=True)
                (directory/f'M{count:03}.json').write_text(json.dumps(form),encoding='utf8')
                count+=1
        return directory

    def test_order_and_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory)
            p=self.fill(base,'pilot')
            m=self.fill(base,'main')
            dest=base/'public.csv'
            self.assertEqual(len(v.export(p,m,dest,lambda _:True)),28)
            self.assertNotIn('145.2.3.4',dest.read_text('utf8'))
            with self.assertRaises(FileExistsError):
                v.export(p,m,dest,lambda _:True)
            with self.assertRaisesRegex(ValueError,'verdict'):
                v.audit(m,'main',lambda _:False)
            (p/'M012.json').unlink()
            with self.assertRaisesRegex(ValueError,'scope'):
                v.audit(p,'pilot',lambda _:True)

    def test_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            p=self.fill(Path(directory),'pilot')
            row=json.loads((p/'M001.json').read_bytes())
            for change in [dict(arm='A'),dict(index=True),dict(edge='host'),dict(reads=0),
                           dict(length=9900),dict(valid=1),dict(private='value')]:
                with patch.dict(row,change),self.assertRaises(ValueError):
                    v.inspect(row,1,'flow','B',lambda _:True)
