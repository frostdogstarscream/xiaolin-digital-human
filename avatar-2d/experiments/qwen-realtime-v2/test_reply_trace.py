import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import provider
import reply_trace as traces
import seeduplex
from websockets.legacy.client import WebSocketClientProtocol


class TimingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def new(self, start, validation=False):
        return traces.ReplyTrace(self.folder, dict(id='turn1', source='voice', text='sensitive'),
                provider.MODEL, validation, start, start+.005, {'event_id':'event_1',
                '_frame_at':start, 'transcript':'sensitive'}, 'request_1')

    def rows(self, name, directory='timing'):
        data=(self.folder/directory/(name+'.jsonl')).read_text()
        self.assertNotIn('sensitive',data)
        return [json.loads(line) for line in data.splitlines()]

    async def test_arrival_keeps_only_first_signal_times(self):
        t=time.monotonic()
        trace=self.new(t)
        for kind in ('input_asr','output_text','voiced_pcm','sensitive'):
            for dt in (.041,.090):
                trace.arrival(kind,dict(_frame_at=t+dt,delta='sensitive'))
        trace.finish('first_pcm',t+.1)
        await traces.drain()
        row,=self.rows('requests')
        self.assertEqual([row[k+'_arrival_ms'] for k in ('input_asr','output_text','voiced_pcm')],
                         [41,41,41])
        self.assertNotIn('sensitive_arrival_ms',row)

    async def test_precise_threshold_and_early_close(self):
        t=time.monotonic()
        trace=self.new(t)
        trace.finish('first_pcm',t+1)
        trace.finish('interrupted',t+3)
        await traces.drain()
        self.assertEqual(len(self.rows('requests')),1)
        self.assertFalse((self.folder/'timing/slow-requests.jsonl').exists())

    async def test_slow_even_if_timer_delayed(self):
        t=time.monotonic()
        trace=self.new(t)
        trace.created(dict(response={'id':'response1'},_frame_at=t+1.12),t+1.13)
        trace.finish('first_pcm',t+1.401,dict(_frame_at=t+1.4,delta='sensitive'))
        await traces.drain()
        row,=self.rows('slow-requests')
        self.assertEqual([row[k] for k in ('created_arrival_ms','created_queue_ms','pcm_arrival_ms',
                         'pcm_queue_ms','elapsed_ms')],[1120,10,1400,1,1401])
        self.assertEqual(row['provider_id'],'request_1')

    async def test_unanswered_and_cancellation_are_recorded_in_isolation(self):
        t=time.monotonic()-1.2
        trace=self.new(t, True)
        await asyncio.sleep(.09)
        await traces.drain()
        self.assertEqual(self.rows('slow-requests','validation-timing')[0]['phase'],'waiting')
        trace.finish('interrupted')
        await traces.drain()
        rows=self.rows('slow-requests','validation-timing')
        self.assertEqual([r['phase'] for r in rows],['waiting','interrupted'])
        self.assertFalse((self.folder/'timing').exists())

    async def test_slow_stage_uses_socket_clock_and_distinguishes_local_backlog(self):
        t=time.monotonic()
        for signal,pcm,consumed in ((1.1,1.2,1.21),(.02,1.2,1.21),(.01,.08,1.21)):
            trace=self.new(t)
            trace.created(dict(response={'id':'id'},_frame_at=t+signal),t+signal)
            trace.finish('first_pcm',t+consumed,dict(_frame_at=t+pcm))
            await traces.drain()
        self.assertEqual([r['longest_stage'] for r in self.rows('slow-requests')],
                         ['before_signal','signal_to_pcm','gateway_queue'])
        self.assertEqual(traces.slow_stage({'pcm_arrival_ms':12}), 'unresolved')

    async def test_wall_clock_and_second_response_are_distinct(self):
        t=time.monotonic()
        trace=self.new(t)
        trace.created(dict(response={'id':'first'},_frame_at=t+.06),t+.06)
        trace.data['resume_at_ms']=700
        trace.created(dict(response={'id':'second'},_frame_at=t+.85),t+.85)
        trace.finish('first_pcm',t+1.31,dict(_frame_at=t+1.30))
        trace.browser(dict(tail_to_reply_ms=2100,audio_clock_ms=1540,extra='sensitive'))
        await traces.drain()
        row,=self.rows('slow-browser')
        self.assertEqual([row['signal_to_pcm_ms'],row['clock_delta_ms']],[450,560])
        self.assertNotIn('extra',row)

    async def test_slow_render_isolated_from_model_timeout(self):
        t=time.monotonic()
        trace=self.new(t,True)
        trace.finish('first_pcm',t+.3,dict(_frame_at=t+.299))
        trace.playback(t+1.5,dict(pcm_to_play_ms=1200,rtc_queue_ms=900))
        await traces.drain()
        row,=self.rows('slow-playback','validation-timing')
        self.assertEqual(row['stop_to_play_ms'],1500)
        self.assertEqual(row['rtc_queue_ms'],900)
        self.assertEqual(self.rows('playback','validation-timing'),[row])
        self.assertFalse((self.folder/'validation-timing/slow-requests.jsonl').exists())
        self.assertFalse((self.folder/'timing').exists())

    async def test_frame_time_precedes_queue_and_cannot_be_forged(self):
        with patch.object(WebSocketClientProtocol,'read_message',new=AsyncMock(return_value='{"type":"response.created","_frame_at":0}')):
            msg=await provider.ArrivalProtocol.read_message.__get__(provider.ArrivalProtocol.__new__(provider.ArrivalProtocol))()
        t=time.monotonic()
        ws=AsyncMock()
        ws.recv.return_value=msg
        event=await provider.read_event(ws)
        self.assertGreater(event['_frame_at'],0)
        self.assertLessEqual(event['_frame_at'],t)


class SeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_asr_audio_and_reply_bridge(self):
        conn=seeduplex.SeedConnection()
        for k in ('started','completed'):
            conn.convert(dict(type=seeduplex.ASR+k,item_id='x',transcript='你好',_frame_at=2.1))
        conn.convert(dict(type='response.output_audio.delta',delta='AAA=',_frame_at=2.2))
        conn.convert(dict(type='response.output_audio.done'))
        conn.convert(dict(type='response.done'))
        events=list(conn.pending)
        self.assertEqual([e['type'] for e in events],['input_audio_buffer.speech_started',
            'input_audio_buffer.speech_stopped',seeduplex.ASR+'completed','response.created',
            'response.audio.delta','response.audio.done','response.done'])
        self.assertEqual(events[3]['_signal'],'response.output_audio.delta')
        self.assertEqual(events[4]['_frame_at'],2.2)
        self.assertEqual(events[3]['response']['id'],events[-1]['response']['id'])

    async def test_reject_unauthorized_and_no_secret_in_error(self):
        with patch.object(seeduplex,'KEY_FILE') as key, patch.object(seeduplex,'ws_connect',new=AsyncMock(side_effect=RuntimeError('sensitive'))):
            key.read_text.return_value='sensitive'
            with self.assertRaises(provider.ProviderError) as ctx:
                await seeduplex.SeedConnection().connect()
            self.assertNotIn('sensitive',str(ctx.exception))
        with patch.dict(seeduplex.os.environ,{'XIAOLIN_SEED_VERIFIED':'0'}):
            self.assertFalse(seeduplex.seed_available())

    async def test_two_consecutive_seed_turns_do_not_reuse_response(self):
        conn=seeduplex.SeedConnection()
        for number in range(2):
            rid='r'+str(number)
            conn.convert(dict(type='response.output_text.delta',response_id=rid,delta='好'))
            conn.convert(dict(type='response.output_audio.delta',delta='AAA='))
            conn.convert(dict(type='response.done'))
            messages=list(conn.pending)
            conn.pending.clear()
            self.assertEqual(messages[0]['response']['id'],rid)
            self.assertEqual(messages[2]['response_id'],rid)
            self.assertEqual(messages[-1]['response']['id'],rid)
            self.assertIsNone(conn.rid)

    async def test_no_cross_provider_key(self):
        with patch.object(provider,'api_key',return_value='test'), patch.object(provider,'ws_connect',new=AsyncMock()) as dial:
            with self.assertRaises(provider.ProviderError):
                await provider.QwenConnection(model=provider.SEED_MODEL).connect()
            dial.assert_not_called()
