import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import rtc_control_continuity as c


def page(name="a"):
    return b"async function refreshCapabilities(){\n  " + name.encode() + b"();\n}\n"


class ControlTest(unittest.TestCase):
    def test_exact_file_set(self):
        a={f:page() for f in c.CHANGE}
        b={f:page('b') for f in c.CHANGE}
        c.compare(a,b)
        for subset in [dict(b, network=b'x'), {**b,c.PAGE:a[c.PAGE]},
                       {k:v for k,v in b.items() if not k.endswith("log_writer.py")}]:
            with self.assertRaises(ValueError):
                c.compare(a,subset)
        with self.assertRaises(ValueError):
            c.compare(a,{**b,c.PAGE:page()+b"other();\n"})

    def test_unique_panel(self):
        self.assertEqual(c.panel_hash(page()),c.panel_hash(page().replace(b"\n",b"\r\n")))
        for s in (b"",page()+page()):
            with self.assertRaises(ValueError):
                c.panel_hash(s)

    def test_consistent_identity_in_both_arms(self):
        for arm in "AB":
            row=dict(arm=arm,watch='watch',panel='page')
            observation=dict(monitorHash='watch',panelHash='page')
            stats=dict(monitor_source='m',panel_source='p',legacy_log=arm=='A',scoped_log=arm=='B')
            def check(r,s):
                return c.identity(row,r,s,('p','m'))
            self.assertEqual(check(observation,stats),'verified')
            self.assertEqual(check(dict(observation,panelHash='old'),stats),'browser')
            self.assertEqual(check(dict(observation,monitorHash='old'),stats),'browser')
            self.assertEqual(check(observation,dict(stats,panel_source='old')),'server')
            for wrong in [dict(legacy_log=True,scoped_log=True),dict(legacy_log=False,scoped_log=False),
                          dict(scoped_log=int(stats['scoped_log'])),dict(scoped_log=None)]:
                self.assertEqual(check(observation,{**stats,**wrong}),'storage')

    def test_frozen_schedule_and_scene_counts(self):
        path=Path(__file__).resolve().parents[3]/"docs/avatar-engine-rtc-b4120-locked.csv"
        self.assertEqual(c.voice.sha(path.read_bytes()),c.PLAN)
        rows=list(csv.DictReader(path.read_text(encoding='utf8').splitlines()))
        self.assertEqual([r['slot'] for r in rows],[f"U{i:02}" for i in range(64)])
        self.assertEqual([r["mode"] for r in rows[:4]],["ordinary"]*4)
        self.assertEqual({r["scoped_log"] for r in rows if r["arm"]=="A"},{"0"})
        self.assertEqual({r["scoped_log"] for r in rows if r["arm"]=="B"},{"1"})
        for j in range(0,64,4):
            group=rows[j:j+4]
            self.assertEqual(''.join(r['arm'] for r in group),'ABBA')
            self.assertEqual(len({r['mode'] for r in group}),1)
        self.assertEqual([sum(c.voice.COUNTS[r['mode']][i] for r in rows)for i in range(5)],
                         [492,88,84,72,36])

    def test_no_reusing_attempts_or_continuing_from_failed_probes(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)
            rows=[dict(arm='A',slot='U'+str(i),mode='ordinary',watch='w',panel='p') for i in range(5)]
            with patch.object(c,'registered',return_value=(rows,{'A':{}},{'A':('p','w')})):
                records=[dict(key=f"{i:012x}",poll_arm="A",files={}) for i in range(5)]
                def analyze(attempts):
                    (path/'ab.jsonl').write_text(''.join(json.dumps(r)+'\n'for r in attempts))
                    return c.analyze(path,None,None,complete=False)
                with self.assertRaisesRegex(ValueError,"unique"):
                    analyze(records[:1]*2)
                def fake(*args,**kwargs):
                    return {'runs':[dict(status='ok') for x in args[1]],'checks':[{}for x in args[1]]}
                with patch.object(c,'audit',side_effect=fake):
                    self.assertTrue(all(r['status']=='control_review' for r in analyze(records[:4])['runs']))
                    with self.assertRaisesRegex(ValueError,'all four'):
                        analyze(records)
                    with self.assertRaisesRegex(ValueError,'arm'):
                        analyze([dict(records[0],poll_arm='B')])


if __name__ == "__main__":
    unittest.main()
