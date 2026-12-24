from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from rtc_allocation_probe import AllocationSamples, FILES, STEPS, allocation_trial, group_allocations
from rtc_allocation_summary import summarize
from rtc_allocation_trial import instrument, questions


class Diagnostic(TestCase):
    @contextmanager
    def trial(self):
        env={'MULTI_AVATAR_RELEASE_ID':'aabbccdd1234','QWEN_DEMO_PORT':'8792',
             'QWEN_DEMO_ORIGIN':'https://127.0.0.1:6445','AVATAR_RTC_RAM_TRACE':'1',
             'AVATAR_RTC_TRIAL':'b3','AVATAR_RTC_SLICE':'1'}
        with tempfile.TemporaryDirectory() as td,patch.dict(os.environ,env):
            root=Path(td)
            (root/'.validating').write_text(env['MULTI_AVATAR_RELEASE_ID'])
            yield root,env

    def test_fail_closed(self):
        with self.trial() as (root,env):
            self.assertTrue(allocation_trial(root,env))
            for k in env:
                self.assertFalse(allocation_trial(root,{**env,k:'no'}))
            (root/'activated.json').touch()
            self.assertFalse(allocation_trial(root,env))
        with self.assertRaises(ValueError):
            instrument(b'not the expected release')
        with self.assertRaises(ValueError):
            questions(b'wrong benchmark')

    @patch('rtc_allocation_probe.tracemalloc')
    def test_preserves_existing_trace_and_closes_own_on_transition(self,trace):
        with self.trial() as (root,_):
            holder=AllocationSamples(Mock())
            trace.is_tracing.return_value=True
            holder.poll(holder.started+75,root)
            holder.close()
            trace.stop.assert_not_called()
            trace.start.assert_not_called()
            active=AllocationSamples(Mock())
            trace.is_tracing.return_value=False
            active.poll(active.started+60,root)
            trace.start.assert_not_called()
            active.poll(active.started+75,root)
            trace.start.assert_called_once_with(1)
            trace.is_tracing.return_value=True
            (root/'activated.json').touch()
            active.poll(active.started+79,root)
            active.close()
            trace.stop.assert_called_once()

    def test_sites_never_disclose_arbitrary_paths(self):
        def stat(name,n):
            return SimpleNamespace(traceback=[SimpleNamespace(filename=name,lineno=n)],size=12,count=1)
        snap=Mock()
        snap.statistics.return_value=[stat('/private/rtc_transport.py',42),
                                      stat('unknown_name',89),stat('/home/private.py',56)]
        result=group_allocations(snap)
        self.assertEqual(result['sites'],[[0,0,24,2],[FILES.index('rtc_transport.py'),42,12,1]])
        self.assertNotIn('private',str(result))

    @patch('rtc_allocation_probe.tracemalloc')
    @patch('rtc_allocation_probe.ram_fields')
    def test_timeline_and_summary(self,read,trace):
        read.side_effect=lambda:dict(resident_kib=4096,file_kib=2048,anon_kib=2000,
                               data_kib=8192,shared_kib=48,threads=17)
        trace.is_tracing.return_value=False
        trace.get_traced_memory.return_value=(100,200)
        trace.get_tracemalloc_memory.return_value=4096
        records=[]
        with self.trial() as (root,_):
            obj=AllocationSamples(records.append)
            obj.poll(obj.started+71,root)
            trace.is_tracing.return_value=True
            for s in STEPS:
                loc=SimpleNamespace(filename='rtp.py',lineno=100)
                trace.take_snapshot.return_value.statistics.return_value=[
                    SimpleNamespace(traceback=[loc],size=s*64,count=s)]
                obj.poll(obj.started+s,root)
                obj.poll(obj.started+s+1,root)
            self.assertTrue(obj.done)
            trace.stop.assert_called_once()
        samples,sites,results=summarize(records)
        self.assertEqual(len(records),6)
        self.assertEqual(results[0]['median_bytes_per_min'],3840)
        self.assertEqual(results[0]['blocks_delta'],1200)
        self.assertFalse(summarize(records[:-1])[2])
        for delta in (dict(sites=[['test',0,0,1]]),dict(index=1),dict(unknown=True),
                      dict(sites=[[0,15,120,7]]),dict(elapsed_ms=9999999)):
            with self.assertRaises(ValueError):
                summarize([dict(records[0],**delta)])
        records[0].update(sites=[],site_count=0)
        self.assertIsNone(summarize(records)[2][0]['bytes_delta'])
