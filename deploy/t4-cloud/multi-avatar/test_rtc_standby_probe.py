from pathlib import Path
import json
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from rtc_standby_probe import (StandbyProbe, StandbyWriter, decode_sample, memory_mib,
                               read_samples, standby_resources, standby_sample)
from rtc_standby_summary import export, stats


class StandbyDiagnostics(unittest.TestCase):
    key='a'*12
    cid='b'*64

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)

    def test_gpu_zero_container_exact(self):
        with patch('subprocess.check_output',side_effect=['8714, 61','1.50GiB / 15GiB']) as run:
            values=standby_resources(self.cid)
            self.assertEqual(values['gpu0_used_mib'],8714)
            self.assertEqual(values['gpu0_util'],61)
            self.assertEqual(values['container_mib'],1536)
            self.assertEqual(run.call_args_list[0][0][0][:3],['nvidia-smi','-i','0'])
            self.assertEqual(run.call_args_list[1][0][0][-1],self.cid)
            self.assertTrue(all(c[1]['timeout']==5 for c in run.call_args_list))
        for c in ('',self.cid[:12],'x'*64,self.cid+'\n'):
            with self.assertRaises(ValueError):
                standby_resources(c)

    def test_timeout_and_format_errors_are_not_zero_usage(self):
        self.assertEqual(memory_mib('1024KiB / 1024GiB'),1)
        self.assertEqual(memory_mib('1048576B / 24GiB'),1)
        self.assertIsNone(memory_mib('4.5G / 20'))
        with patch('subprocess.check_output',side_effect=[
                subprocess.TimeoutExpired('probe',5),'--','N/A, 0',OSError('unavailable')]):
            for _ in range(2):
                self.assertEqual(set(standby_resources(self.cid)),{'read_ms'})

    def test_whitelist_and_timing(self):
        status=dict(release_id=self.key,session_present=True,voice_awake=False,wake_checks=8,
                    wake_word='private',render_error='private',mic_bytes=23.4,model_connects=True,
                    audio_queue=-1)
        self.assertEqual(standby_sample(status,100),dict(elapsed_ms=100,session_present=1,
                             voice_awake=0,wake_checks=8,render_error=1))
        when=[103.]
        gate=threading.Event()
        def pending(cid):
            gate.wait(2)
            return dict(container_mib=3.5,gpu0_util=13,other='private')
        probe=StandbyProbe(self.key,self.cid,clock=lambda:when[0],query=pending)
        self.addCleanup(probe.close)
        self.addCleanup(gate.set)
        self.assertIsNone(probe.poll(status))
        when[0]+=3
        self.assertIsNone(probe.poll(status))
        gate.set()
        probe.pending.result(timeout=2)
        with self.assertRaises(ValueError):
            probe.poll(dict(status,release_id='0'*12))
        row=probe.poll(dict(status,wake_checks=99))
        self.assertEqual(row['elapsed_ms'],0)
        self.assertEqual(row['wake_checks'],8)
        self.assertNotIn('private',json.dumps(row))
        when[0]=134
        self.assertIsNone(probe.poll(status))
        probe.pending.result(timeout=2)
        self.assertEqual(probe.poll(status)['elapsed_ms'],31000)

    def test_writer_chunking_and_separate_export(self):
        source=self.root/'raw'
        writer=StandbyWriter(source)
        for data in (b'other\nresour',b'ces {"elapsed_ms":100,"gpu0_util":0}\nok\nresources ',
                     b'{"elapsed_ms":15000,"gpu0_util":34}\nresources {"elapsed_ms":'):
            writer.receive(data)
        self.assertEqual(len(read_samples(source)),2)
        with self.assertRaises(FileExistsError):
            StandbyWriter(source).receive(b'resources {"elapsed_ms":1}\n')
        out=self.root/'out'
        s=export(source,out)
        self.assertEqual(s['longest_gap_ms'],14900)
        self.assertEqual(s['gpu0_util']['low'],0)
        self.assertEqual(s['gpu0_util']['high'],34)
        self.assertEqual(s['container_mib']['missing'],2)
        self.assertNotIn('median_difference',s['gpu0_util'])
        self.assertEqual(s,json.loads((out/'resource-summary.json').read_bytes()))
        self.assertNotIn('other',(out/'resources.csv').read_text())
        with self.assertRaises(FileExistsError):
            export(source,out)

    def test_invalid_or_unordered(self):
        for values in (dict(),dict(elapsed_ms=-1),dict(elapsed_ms=5),dict(elapsed_ms=True),
                       dict(elapsed_ms=6,other='private'),dict(elapsed_ms=6,rtc_connected=1.0),
                       dict(elapsed_ms=7,session_present=2),dict(elapsed_ms=7,gpu0_util=101),
                       dict(elapsed_ms=8,container_mib=float('nan')),dict(elapsed_ms=9,read_ms=2**99)):
            with self.assertRaises(ValueError):
                decode_sample(json.dumps(values),5)
        with self.assertRaises(ValueError):
            stats([])

    def test_trends_exclude_wake_and_interrupted_runs(self):
        rows=[dict(elapsed_ms=i*30000,session_present=1,rtc_connected=1,wake_listening=1,
                   voice_awake=int(i==0 or i==60),provider_connected=int(i==0),
                   mic_bytes=i*100,container_mib=999 if i in (0,60) else i+100)
              for i in range(61)]
        s=stats(rows)
        self.assertEqual(s['standby_samples'],59)
        self.assertEqual(s['container_mib']['median_difference'],39)
        self.assertEqual(s['mic_standby_delta'],5800)
        self.assertEqual(s['standby_provider_samples'],0)
        self.assertNotIn('median_difference',stats(rows[:25]+rows[26:])['container_mib'])
        rows[22]['rtc_connected']=0
        rows[35]['mic_bytes']=3400
        s=stats(rows)
        self.assertEqual(s['disconnected_or_missing_during_session'],1)
        self.assertEqual(s['mic_stalls'],1)
        self.assertNotIn('median_difference',s['container_mib'])

    def test_local_chart_only_accepts_validated_samples(self):
        from rtc_trial_report import attach_resources
        probe=self.root/'test.jsonl'
        rows=[dict(elapsed_ms=i*30000,mic_bytes=i*32000,gpu0_used_mib=1234,
                   rtc_connected=1,container_mib=0.5+i) for i in range(4)]
        del rows[2]['gpu0_used_mib']
        probe.write_text(''.join(json.dumps(r)+'\n' for r in rows),encoding='utf8')
        target=self.root/'W01-resources'
        export(probe,target)
        table={k:dict(row=dict(slot=k)) for k in ('W01','X00','./W01')}
        attach_resources(table,self.root)
        self.assertEqual(table['W01']['resources'],rows)
        self.assertNotIn('resources',table['X00'])
        self.assertNotIn('resources',table['./W01'])
        csv_file=target/'resources.csv'
        body=csv_file.read_text(encoding='utf8')
        for invalid in (body.replace('0.5','-0.5'),body.replace('0.5','500.5'),
                        body.replace('gpu0_used_mib','extra'),body.replace('1234','false')):
            csv_file.write_text(invalid,encoding='utf8')
            with self.assertRaises(ValueError):
                attach_resources(table,self.root)
