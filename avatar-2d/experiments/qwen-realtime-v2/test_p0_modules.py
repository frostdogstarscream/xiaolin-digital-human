import asyncio
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fay_audio import FayAudioInbox
from log_writer import DialogueWriter
from performance_monitor import PerformanceMonitor


class AudioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context=dict(turn_id='new',controller_id='controller',epoch=2)
        self.box=FayAudioInbox('gateway-turn',self.context)

    def packet(self,seq=0,cid='native',**extra):
        return dict(dict(CONV_ID=cid,CONV_MSG_NO=seq,Value='part',IsFirst=seq==0,
                         Action=dict(self.context,conversation_id=cid)),**extra)

    async def test_no_guessing_from_active_turn(self):
        b=self.box
        b.accept(self.packet(cid='old',Action=dict(self.context,turn_id='old',conversation_id='old')))
        b.accept(self.packet(cid='old',Action=None))
        self.assertIsNone(b.cid)
        b.accept(self.packet())
        b.accept(self.packet(1,'old',Value='',Action=None,IsEnd=True))
        self.assertIsNone(b.last)
        self.assertEqual((await b.get())['turn_id'],'gateway-turn')
        b.accept(self.packet(0,IsEnd=True,Value='',Action=None))
        self.assertIsNone(await b.get())

    async def test_full_terminal_and_order(self):
        b=self.box
        for i in [0,2,2,1,*range(3,64),64]:
            b.accept(self.packet(i,IsEnd=i==64))
        self.assertEqual([(await b.get())['seq'] for _ in range(65)],list(range(65)))
        self.assertIsNone(await b.get())
        self.assertEqual(b.metrics['duplicate'],1)

    async def test_terminal_arrives_first_at_capacity(self):
        b=self.box
        b.accept(self.packet(64,IsEnd=True))
        for i in range(64):
            b.accept(self.packet(i))
        for i in range(65):
            self.assertEqual((await b.get())['seq'],i)
        self.assertIsNone(await b.get())

    async def test_control_end_is_not_queued_as_payload(self):
        b=self.box
        for i in range(64):b.accept(self.packet(i))
        b.accept(self.packet(63,Value='',Action=None,IsEnd=True))
        for i in range(64):self.assertEqual((await b.get())['seq'],i)
        self.assertIsNone(await b.get())

    async def test_overflow_is_explicit_and_cancellation_wakes_reader(self):
        for i in range(65):self.box.accept(self.packet(i))
        with self.assertRaisesRegex(RuntimeError,'overflow'):await self.box.get()
        self.setUp()
        task=asyncio.create_task(self.box.get())
        await asyncio.sleep(0)
        self.box.close()
        with self.assertRaises(asyncio.CancelledError):await task


class NativeSenderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import ast
        import importlib.util
        from types import SimpleNamespace as NS
        root=Path(__file__).resolve().parents[2]
        spec=importlib.util.spec_from_file_location('installer',root/'tools/install_automatic_gestures.py')
        installer=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        path=Path(os.environ.get('AVATAR_TEST_FAY_ROOT') or installer.FAY)/'core/fay_core.py'
        if not path.is_file():
            self.skipTest('Optional native Fay checkout unavailable')
        source=installer.transform_audio_end(path.read_text(encoding='utf-8-sig'))
        self.assertEqual(installer.transform_audio_end(source),source)
        fn=next(node for node in ast.walk(ast.parse(source)) if isinstance(node,ast.FunctionDef)
                and node.name=='__send_human_audio_ordered')
        self.context=dict(controller_id='test',turn_id='fixture',epoch=1)
        self.box=FayAudioInbox('gw',self.context)
        self.out=[]
        def deliver(message):
            self.out.append(message['Data'])
            self.box.accept(message['Data'])
        ns=dict(time=time,wsa_server=NS(get_instance=lambda:NS(add_cmd=deliver)),
                avatar_gestures=NS(signal=lambda user,cid:dict(self.context,conversation_id=cid)))
        exec(compile(ast.Module(body=[fn],type_ignores=[]),'<native sender>','exec'),ns)
        self.state=NS(human_audio_first_wait_seconds=.25,human_audio_order_lock=threading.Lock(),human_audio_order_map={})
        self.send=ns[fn.name]

    def push(self,seq,end=False,empty=False):
        data=dict(CONV_ID='native',CONV_MSG_NO=seq,IsEnd=int(end),EmptyTurn=empty,
                  IsFirst=seq==0,Value='' if end else '/audio/test',
                  Action=None if end else dict(self.context,conversation_id='native'))
        self.send(self.state,dict(Data=data),'Avatar2D','native',seq,end)

    async def test_end_after_last_packet(self):
        self.push(0)
        self.push(0,end=True)
        self.assertEqual(len(self.out),2)
        self.assertEqual((await self.box.get())['seq'],0)
        self.assertIsNone(await asyncio.wait_for(self.box.get(),.3))
        self.assertFalse(self.state.human_audio_order_map)

    async def test_end_before_last_packet_does_not_truncate(self):
        self.push(2,end=True)
        self.push(1)
        self.push(0)
        self.push(2)
        self.assertEqual([(await asyncio.wait_for(self.box.get(),.3))['seq'] for _ in range(3)],[0,1,2])
        self.assertIsNone(await asyncio.wait_for(self.box.get(),.3))
        self.assertFalse(self.state.human_audio_order_map)

    async def test_empty_response(self):
        self.push(0,end=True,empty=True)
        self.assertIsNone(await asyncio.wait_for(self.box.get(),.3))
        self.assertFalse(self.state.human_audio_order_map)


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_late_old_audio_duplicate_and_full_window_finish_once(self):
        await self.simulate()

    async def test_first_failed_download_falls_back_once(self):
        await self.simulate(fail_at=0)

    async def test_broken_stream_never_replays(self):
        await self.simulate(fail_at=1)

    async def test_full_queue_fails_once(self):
        await self.simulate(overflow=True)

    async def simulate(self, fail_at=None, overflow=False):
        from unittest.mock import MagicMock, AsyncMock
        from contextlib import asynccontextmanager
        from fay_bridge import FayTurnRunner
        session=MagicMock()
        session.emit=AsyncMock()
        session.report_error=AsyncMock()
        session.jobs={}
        session.turn={'id':'gateway','epoch':2}
        session.gateway.settings.enabled.return_value=False
        context=dict(controller_id='controller',turn_id='current',epoch=2)
        session.actions.context.return_value=context
        http=MagicMock()
        runner=FayTurnRunner(http)
        runner.running=True
        downloaded=[]
        async def content():
            yield b'data: {"choices":[{"delta":{"content":"ok"}}]}'
            yield b'data: [DONE]'
        @asynccontextmanager
        async def post(url,**kw):
            box=runner.inbox
            self.assertEqual(kw['json']['avatar_context'],context)
            for i in [-1,0,2,1,2,*range(3,65)]:
                cid='old' if i<0 else 'new'
                action=dict(context,conversation_id=cid)
                if i<0:action['epoch']=1
                box.accept(dict(Action=action,CONV_ID=cid,CONV_MSG_NO=max(0,i),
                                Value='/audio/'+str(i),IsEnd=i==64 and not overflow))
            yield MagicMock(status=200,content=content())
        @asynccontextmanager
        async def get(url,**kw):
            downloaded.append(int(url.rsplit('/',1)[-1]))
            yield MagicMock(status=503 if downloaded[-1]==fail_at else 200,read=AsyncMock(return_value=b'pcm'))
        http.post=post
        http.get=get
        with patch('fay_bridge.ensure_fay_live',new=AsyncMock(return_value=True)), \
             patch('fay_bridge.synthesize_fallback_pcm16k',new=AsyncMock(return_value=b'1'*640)) as fallback, \
             patch('fay_bridge.decode_audio_to_pcm16k',return_value=b'0'*640):
            await asyncio.wait_for(runner.run_turn(session,session.turn,'test'),3)
        self.assertIsNone(runner.inbox)
        self.assertEqual(runner.audio_metrics['download_or_decode_error'],int(fail_at is not None))
        self.assertEqual(runner.audio_metrics['overflow'],int(overflow))
        self.assertEqual(fallback.await_count,int(fail_at==0))
        if overflow or fail_at==1:
            session.report_error.assert_awaited_once()
            session.finish_audio.assert_not_called()
            self.assertNotIn('response_done',[a.args[0] for a in session.emit.await_args_list])
            return
        count=1 if fail_at==0 else 65
        self.assertEqual(downloaded,list(range(count)))
        session.report_error.assert_not_called()
        session.finish_audio.assert_called_once()
        self.assertEqual(session.finish_audio.call_args.args[0]['audio_bytes'],count*640)
        self.assertEqual(sum(c.args[0]=='response_done' for c in session.emit.await_args_list),1)
        self.assertEqual(runner.audio_metrics['unbound'],1)
        self.assertEqual(runner.audio_metrics['duplicate'],1)


class MonitorTests(unittest.TestCase):
    @patch('performance_monitor.enqueue')
    def test_only_safe_numbers(self,enqueue):
        m=PerformanceMonitor(Path('.'))
        m.observe(dict(framesDecoded=True,window_ms=1000))
        enqueue.assert_not_called()
        m.observe(dict(framesDecoded=0,window_ms=1000,video_received=300,framesReceived=0,
                       token='secret',rtt_ms=-8,video_lost=True),validation=True)
        m.observe(dict(framesDecoded=3,window_ms=1000))
        enqueue.assert_called_once()
        path,row=enqueue.call_args.args
        self.assertEqual(path.parent.name,'validation-timing')
        self.assertEqual(row['state'],'incomplete_frames')
        self.assertFalse({'video_lost','token','rtt_ms'} & row.keys())


class WriterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.w=DialogueWriter(Path(tmp.name),capacity=4)
        self.addAsyncCleanup(self.w.close)

    async def test_order_and_shutdown(self):
        self.w.start_turn('a')
        detail={'delay':3}
        self.w.update_turn('a',detail=detail,status='completed')
        detail['delay']=4
        data=await self.w.admin('export_jsonl',limit=50)
        self.assertIn('delay',data)
        await self.w.admin('clear')
        self.w.start_turn('b')
        await self.w.close()
        self.assertEqual(self.w.completed,5)
        self.assertFalse(self.w.start_turn('closed'))

    async def test_event_loop_can_release_blocked_writer(self):
        release=threading.Event()
        def slow(*a,**kw):
            if not release.wait(2):raise TimeoutError
        with patch.object(self.w.store,'start_turn',slow):
            for n in range(5):self.w.start_turn(str(n))
            self.assertEqual(self.w.rejected,1)
            await asyncio.sleep(.03)
            release.set()
            await self.w.close()
        self.assertEqual(self.w.errors,0)
        self.assertEqual(self.w.completed,4)

    async def test_store_error_is_counted(self):
        with patch.object(self.w.store,'_db',side_effect=OSError('synthetic')):
            self.w.start_turn('failed')
            await self.w.queue.join()
        self.assertEqual(self.w.errors,1)
