import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

import rtc_memory_sample as probe
from rtc_memory_breakdown import export, summarize

KEY="1234567890ab"
CID="01234567"*8


class Inspection(TestCase):
    def test_reject_unknown_container_before_sampling(self):
        with patch.object(probe,'docker') as read:
            for key in ('abc','123/567890ab','..','A'*12):
                with self.assertRaises(ValueError):
                    probe.target(key)
            read.assert_not_called()
            for record in (f'{CID} /render-ab-{KEY} 123 1 true {KEY}',
                           f'{CID} /render-ab-{KEY} 123 0 true 333333333333',
                           f'{CID} /another 123 0 true {KEY}',
                           f'{CID} /render-ab-{KEY} 123 0 false {KEY}'):
                read.return_value=record
                with self.assertRaises(ValueError):
                    probe.target(KEY)
            read.return_value=f'{CID} /render-ab-{KEY} 123 0 true {KEY}'
            self.assertEqual(probe.target(KEY),(CID,123))

    def test_require_exact_cgroup_for_v1_and_v2(self):
        for inp in ['0::/','0::/docker/'+CID[:-1],'8:memory:/docker/../'+CID,'8:cpu:/docker/'+CID]:
            with patch.object(Path,'read_text',return_value=inp),self.assertRaises(ValueError):
                probe.membership(12,CID)
        for inp in ['9:cpu:/\n8:memory:/docker/'+CID,'0::/system.slice/docker-'+CID+'.scope']:
            with patch.object(Path,'read_text',return_value=inp):
                self.assertIn(CID,probe.membership(12,CID).name)

    def test_only_whitelisted_memory_counters(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            (root/'memory.stat').write_text('anon 4096\nunknown 4096\nfile 8192\n')
            (root/'memory.current').write_text('16384\n')
            self.assertEqual(probe.memory(root),dict(cg_anon_kib=4,cg_file_kib=8,cg_kib=16))

    @patch('rtc_memory_sample.target',return_value=(CID,42))
    @patch('rtc_memory_sample.docker',return_value='PID\n42\n43')
    @patch('rtc_memory_sample.membership',return_value='sample')
    @patch('rtc_memory_sample.memory',return_value={})
    def test_aggregate_without_pid_or_name(self,mem,membership,top,target):
        status='Name:   hidden\nPid:    42\nVmRSS:  9000 kB\nRssAnon: 1234 kB\nThreads: 5\n'
        with patch.object(Path,'read_text',return_value=status):
            row=probe.sample(KEY,(CID,42),'sample')
        self.assertEqual(row['resident_kib'],18000)
        self.assertEqual(row['largest_anon_kib'],1234)
        self.assertNotIn('hidden',str(row))
        self.assertNotIn('pid',str(row))
        with self.assertRaises(ValueError):
            probe.sample(KEY,(CID,45),'sample')


class MemorySummary(TestCase):
    def setUp(self):
        self.data=[dict(index=n,elapsed_ms=30000*n,read_ms=5,resident_kib=32768+250*n,
                        processes=1,cg_inactive_file_kib=1) for n in range(61)]

    def test_full_and_changed(self):
        summary,stats=summarize(self.data)
        self.assertTrue(summary['complete'])
        mem=next(r for r in stats if r['field']=='resident_kib')
        self.assertEqual((mem['net'],mem['median_change_per_min']),(15000,500))
        self.data[-1]['processes']=2
        self.assertTrue(all(r['net'] is None for r in summarize(self.data)[1]))

    def test_incomplete_is_recorded_no_rate(self):
        self.data[-1]=dict(index=60,elapsed_ms=1800000,read_ms=20,unavailable=1)
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'source'
            p.write_text(''.join(json.dumps(s)+'\n' for s in self.data))
            summary,stats=export(p,Path(td)/'output')
        self.assertFalse(summary['complete'])
        self.assertTrue(all(r['net'] is None for r in stats))

    def test_rejects_mixed_data(self):
        for change in [dict(pid=20),dict(index=0),dict(threads=False),dict(elapsed_ms=250),
                       dict(unknown='string'),dict(anon_kib=-1),dict(unavailable=1)]:
            rows=self.data.copy()
            rows[1]=dict(rows[1],**change)
            with self.assertRaises(ValueError):
                summarize(rows)
