import asyncio
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
from rtc_loop_worker import PipeBrowser,browser,run_isolated


class Child:
    def __init__(self,line=b'{"ok":true}\n'):
        self.stdin=BytesIO()
        self.stdout=BytesIO(line)
        self.returncode=None
        self.timeout=False
        self.killed=False

    def wait(self,timeout):
        if self.timeout and not self.killed:
            raise subprocess.TimeoutExpired('node',timeout)
        self.returncode=-1 if self.killed else 0
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed=True


class Worker(unittest.IsolatedAsyncioTestCase):
    async def test_exchange_one_frame_and_eof(self):
        child=Child()
        env={}
        with patch('rtc_loop_worker.subprocess.Popen',return_value=child) as spawn:
            async with browser(Path(__file__).with_name('rtc_ice_lab.cjs'),env) as pipe:
                self.assertEqual(await pipe.request({'a':30}),{'ok':True})
                self.assertEqual(child.stdin.getvalue(),b'{"a": 30}\n')
            self.assertEqual(spawn.call_args[0][0][0],'node')
            self.assertIs(spawn.call_args.kwargs['env'],env)
        self.assertTrue(child.stdin.closed and child.stdout.closed)
        self.assertFalse(child.killed)

    async def test_no_other_driver_or_directory(self):
        for path in [Path(__file__).with_name('main.cjs'),Path(__file__).parent/'other/rtc_ice_lab.cjs']:
            with patch('rtc_loop_worker.subprocess.Popen') as spawn:
                with self.assertRaises(ValueError):
                    async with browser(path,{}):
                        self.fail()
                spawn.assert_not_called()

    async def test_reject_overlap_and_invalid_command(self):
        pipe=PipeBrowser(Child())
        pipe.busy=True
        with self.assertRaises(RuntimeError):
            await pipe.request({})
        pipe.busy=False
        with self.assertRaises(ValueError):
            await pipe.request({'number':float('inf')})
        with patch('rtc_loop_worker.LIMIT',8),self.assertRaises(ValueError):
            await pipe.request({'number':9})
        self.assertEqual(pipe.child.stdin.getvalue(),b'')

    async def test_failed_browser_is_reaped(self):
        for message in (b'',b'{}',b'[]\n',b'{"error":"timeout"}\n'):
            child=Child(message)
            with patch('rtc_loop_worker.subprocess.Popen',return_value=child):
                with self.assertRaises(RuntimeError):
                    async with browser(Path(__file__).with_name('rtc_pulse_lab.cjs'),{}) as pipe:
                        await pipe.request({})
            self.assertTrue(child.killed and child.stdout.closed)
            self.assertEqual(child.returncode,-1)

    async def test_stalled_cleanup_fails_and_reaps(self):
        child=Child()
        child.timeout=True
        with patch('rtc_loop_worker.subprocess.Popen',return_value=child):
            with self.assertRaisesRegex(RuntimeError,'cleanup'):
                async with browser(Path(__file__).with_name('rtc_pulse_lab.cjs'),{}):
                    pass
        self.assertTrue(child.killed and child.stdout.closed)
        self.assertEqual(child.returncode,-1)


@unittest.skipUnless(sys.platform=='win32','Windows offline worker')
class LocalLoop(unittest.TestCase):
    def test_private_loop_no_policy_change(self):
        policy=asyncio.get_event_loop_policy()
        result={}
        async def check():
            self.assertIsInstance(asyncio.get_running_loop(),asyncio.SelectorEventLoop)
        run_isolated(check(),result)
        self.assertIs(policy,asyncio.get_event_loop_policy())
        self.assertEqual(result,{'backend':'selector','loopFaults':[]})

    def test_uncaught_callback_exception_not_hidden(self):
        result={}
        async def inject():
            loop=asyncio.get_running_loop()
            def fail():
                raise RuntimeError('sensitive data')
            loop.call_soon(fail)
        with self.assertRaisesRegex(RuntimeError,'Loop errors'):
            run_isolated(inject(),result)
        self.assertEqual(result['loopFaults'],[{'os_error':False,'code':None}])
