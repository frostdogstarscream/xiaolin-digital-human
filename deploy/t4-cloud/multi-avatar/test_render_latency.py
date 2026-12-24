"""CPU regression checks of the packaged render functions without CUDA dependencies."""
import ast
import json
import tempfile
from summarize_reply_trace import summary
import queue
import time
import threading
import unittest
from itertools import islice
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from check_lip_alignment import match


def load_function(filename, name):
    path = Path(__file__).parent / 'presenter-50fps' / filename
    tree = ast.parse(path.read_text(encoding='utf8'))
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    scope = dict(np=np, time=time, islice=islice, queue=queue,
                 base=SimpleNamespace(AudioFrameData=packet), LEFT_HIST_CHUNKS=30)
    exec(compile(tree, str(path), 'exec'), scope)
    return scope[name]


def packet(data, kind):
    return SimpleNamespace(data=data, type=kind, userdata={})


def asr(right):
    state = SimpleNamespace(fast_idle=True, batch_size=4, stride_right_size=right,
                            queue=queue.Queue(), output_queue=queue.Queue(), feat_queue=queue.Queue(),
                            chunk=320, parent=None, preview_silence=np.zeros(320, np.float32))
    state.frames=[state.preview_silence]*(30+right)
    for _ in range(right):
        state.output_queue.put(packet(state.preview_silence, 1))
    return state


class SessionBuffers(unittest.TestCase):
    def test_release_detaches_only_its_own_objects_and_preserves_shared_assets(self):
        path = Path(__file__).parent / 'presenter-50fps' / 'engine50.py'
        tree = ast.parse(path.read_text(encoding='utf8'))
        cls = next(c for c in tree.body if isinstance(c, ast.ClassDef) and c.name == 'Presenter')
        tree.body = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'release_session_buffers']
        scope = dict(base=SimpleNamespace(clear_queue=lambda q: q.clear()))
        exec(compile(tree, str(path), 'exec'), scope)
        shared = SimpleNamespace(model=object(), frames=[1, 2], compose_alpha_256=object())
        active = object()
        owner = SimpleNamespace(assets=shared, model=shared.model, _alpha_cache={7: object()},
                                pending_audio=[1], transitions=object(), idle_scheduler=object(),
                                _pending_bundle=shared, _ema_pred=object())
        owner.asr = SimpleNamespace(queue=[1], output_queue=[2], feat_queue=[3], parent=owner)
        owner.output = SimpleNamespace(_player=object(), parent=owner)
        owner.tts = SimpleNamespace(parent=active)
        owner._infer = wrapper = object()
        owner.output.push_video_frame = replacement = object()
        owner._instruments = [(owner, "_infer", wrapper), (owner.output, "push_video_frame", object())]
        for _ in range(2):
            scope["release_session_buffers"](owner)
        self.assertIs(owner.assets, shared)
        self.assertIs(owner.model, shared.model)
        self.assertEqual(shared.frames, [1, 2])
        self.assertIs(owner.tts.parent, active)
        self.assertIs(owner.output.push_video_frame, replacement)
        self.assertFalse(hasattr(owner, "_infer"))
        self.assertIsNone(owner.asr.parent)
        self.assertIsNone(owner.output._player)
        self.assertFalse(owner._instruments or owner.pending_audio or owner._alpha_cache)
        self.assertFalse(owner.asr.queue or owner.asr.output_queue or owner.asr.feat_queue)


class PacketAlignment(unittest.TestCase):
    def test_full_preview_advances_uncommitted_silence_only(self):
        step=load_function('engine50.py','step_audio_packets50')
        for scenario in ('ready','short','disabled','nonempty','generation','other','active','closing','reset'):
            with self.subTest(scenario=scenario):
                state=asr(10)
                state.advance_idle=scenario!='disabled'
                state.parent=SimpleNamespace(lock=threading.RLock(),generation=9,
                    reset_requested=threading.Event(),_active_audio=scenario=='active',
                    _post_speech_hold=int(scenario=='closing'))
                if scenario=='reset':state.parent.reset_requested.set()
                if scenario=='nonempty':
                    state.output_queue.queue[-1].data=state.frames[-1]=np.ones(320,np.float32)
                count=15 if scenario=='short' else 19
                for i in range(count):
                    p=packet(np.full(320,i+1,np.float32),0)
                    p.userdata.update(id='old' if scenario=='other' and i==12 else 'one',
                                      generation=8 if scenario=='generation' else 9)
                    if not i:p.userdata.update(status='start',_burst_head=True)
                    state.queue.put(p)
                received=[]
                for batch in range(8):
                    step(state)
                    window=state.feat_queue.get().reshape(44,320)
                    for i in range(4):
                        frame=state.output_queue.get()
                        np.testing.assert_array_equal(window[30+i],frame.data)
                        if frame.type==0:
                            if not received:self.assertEqual(batch*4+i,6 if scenario=='ready' else 10)
                            received.append(frame.data[0])
                self.assertEqual(received,list(range(1,count+1)))

    def test_missing_future_audio_can_arrive_one_batch_late(self):
        step=load_function('engine50.py','step_audio_packets50')
        state=asr(5)
        state.parent=SimpleNamespace(_active_audio='turn')
        def supply(i):
            return packet(np.full(320,i,np.float32),0)
        for i in range(5):
            state.output_queue.queue[i]=supply(i+1)
            state.frames[30+i]=state.output_queue.queue[i].data
        state.queue.put(supply(6))
        for batch in range(3):
            if batch==1:
                for i in range(7,17):state.queue.put(supply(i))
            step(state)
            window=state.feat_queue.get().reshape(44,320)
            for j in range(4):
                frame=state.output_queue.get_nowait()
                self.assertEqual(frame.data[0],batch*4+j+1)
                np.testing.assert_array_equal(frame.data,window[30+j])
            self.assertEqual(state.output_queue.qsize(),[2,5,4][batch])
            self.assertEqual(len(state.frames),30+state.output_queue.qsize())

    def test_active_audio_waits_for_late_packet_but_end_and_idle_stay_fast(self):
        step=load_function('engine50.py','step_audio_packets50')
        for state_name in ('active','ending','idle','starved'):
            state=asr(5)
            state.parent=SimpleNamespace(_active_audio=None if state_name=='idle' else 'turn')
            if state_name=='ending':
                end=state.output_queue.queue[-1]
                end.type=0
                end.userdata['end']=True
            waits=[]
            now=[0.]
            step.__globals__['time']=SimpleNamespace(monotonic=lambda:now[0])
            def get(timeout):
                waits.append(timeout)
                if state_name=='active' and timeout>=.009:
                    now[0]+=.009
                    return packet(np.ones(320,np.float32),0)
                now[0]+=timeout
                raise queue.Empty
            state.queue.get=get
            step(state)
            if state_name=='active':
                self.assertEqual(state.output_queue.queue[5].type,0)
            if state_name in ('active','starved'):
                self.assertEqual(waits[0],.016)
                self.assertAlmostEqual(now[0],.016)
            else:
                self.assertEqual(waits,[.001]*4)

    def test_only_uncommitted_silence_moves_when_first_chunk_is_complete(self):
        step=load_function('engine50.py','step_audio_packets50')
        for scenario in ('fast','trim160','base','short','stale','speaking','closing','mixed','nonempty','reset'):
            with self.subTest(scenario=scenario):
                state=asr(5)
                state.parent=SimpleNamespace(lock=threading.RLock(),generation=9,
                    reset_requested=threading.Event(),_active_audio=scenario=='speaking',
                    _post_speech_hold=5 if scenario=='closing' else 0)
                if scenario=='reset':state.parent.reset_requested.set()
                if scenario=='nonempty':
                    state.frames[-1]=state.output_queue.queue[-1].data=np.ones(320,np.float32)
                count={'short':10,'trim160':11}.get(scenario,31)
                advance={'fast':3,'trim160':2}.get(scenario,0)
                for i in range(count):
                    frame=packet(np.full(320,i+1,np.float32),0)
                    frame.userdata.update(id=('y' if scenario=='mixed' and i==4 else 'x'),
                                          generation=8 if scenario=='stale' else 9)
                    if not i:frame.userdata.update(status='start',_burst_head=scenario!='base')
                    state.queue.put(frame)
                received=[]
                for batch in range(10):
                    step(state)
                    window=state.feat_queue.get().reshape(44,320)
                    if not batch:
                        start=35-advance
                        self.assertEqual(window[start,0],1)
                        if scenario=='trim160':np.testing.assert_array_equal(window[33:44,0],np.arange(1,12))
                        if scenario=='fast':np.testing.assert_array_equal(window[32:44,0],np.arange(1,13))
                    for i in range(4):
                        frame=state.output_queue.get()
                        np.testing.assert_array_equal(window[30+i],frame.data)
                        if frame.type==0:
                            if not received:
                                self.assertEqual(frame.userdata.get('_advanced',0),advance)
                                self.assertIn('_read_at',frame.userdata)
                            received.append(frame.data[0])
                self.assertEqual(received,list(range(1,count+1)))

    def test_trace_report_keeps_model_wait_separate_from_slow_playback(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            base=dict(model='qwen',source='voice',turn_id='private-id',validation=False)
            rows=[dict(base,phase='waiting',elapsed_ms=1010),
                  dict(base,phase='first_pcm',elapsed_ms=1100,longest_stage='before_signal')]
            (folder/'slow-requests.jsonl').write_text('\n'.join(map(json.dumps,rows)))
            play=dict(base,phase='playing',pcm_to_play_ms=1101,stop_to_play_ms=2201,
                      pcm_pack_ms=0,input_wait_ms=5,lookahead_ms=1020,infer_batch_ms=20,
                      compose_push_ms=16,rtc_queue_ms=40)
            (folder/'playback.jsonl').write_text(json.dumps(play)+'\n'+json.dumps(dict(play,validation=True)))
            result=summary(folder)
            self.assertEqual(result['slow_requests'],1)
            self.assertEqual(result['longest'][0]['pcm_to_play_ms'],1101)
            self.assertNotIn('private-id',json.dumps(result))
            self.assertEqual(result['voice_playback']['qwen']['longest_render_stage_over_1s'],{'lookahead_ms':1})

    def test_mouth_patch_match_detects_one_frame_shift_in_either_direction(self):
        frame=np.random.default_rng(123).random((32,8,8))
        for lag in (-1,0,1):
            found, errors=match(frame,np.roll(frame,lag,axis=0))
            self.assertEqual(found,lag)
            self.assertEqual(min(errors),0)

    def test_prime_waits_for_first_recv_or_disconnect(self):
        wait = load_function('render50.py', '_wait_for_media')
        for abort in (True, False):
            demand, stop = threading.Event(), threading.Event()
            state = SimpleNamespace(media_demand=demand, stats={})
            worker = threading.Thread(target=wait, args=(state,stop), daemon=True)
            worker.start()
            worker.join(.075)
            self.assertTrue(worker.is_alive())
            (stop if abort else demand).set()
            worker.join(1)
            self.assertFalse(worker.is_alive())
            self.assertIn('render_demand_wait_ms', state.stats)
            self.assertIs(demand.is_set(), not abort)
        wait(SimpleNamespace(), threading.Event())

    def test_prime_does_not_deliver_dummy_media_or_advance_state(self):
        prime=load_function('render50.py','_prime_render_thread')
        calls=[]
        def infer(tokens,pcm):
            self.assertEqual(tokens,[('idle',0)]*4)
            self.assertEqual(pcm.shape,(44*320,))
            self.assertFalse(pcm.any())
            return ['prediction']*4
        media=SimpleNamespace(pose=('idle',0),batch_size=4,chunk=320,stats={},_infer=infer,
                              _compose=lambda *args:calls.append(args))
        prime(media)
        self.assertEqual(media.pose,('idle',0))
        self.assertEqual(calls,[(media.pose,'prediction')])
        self.assertIn('render_warmup_ms',media.stats)
        self.assertIsNone(media._ema_pred)

    def test_exact_center_with_any_packet_phase_and_partial_preview(self):
        step = load_function('engine50.py', 'step_audio_packets50')
        for right in (5, 10):
            for prefix in range(4):
                for count in (1, 4, 7, 10, 31):
                    state=asr(right)
                    for _ in range(prefix):
                        state.queue.put(packet(state.preview_silence,1))
                    for i in range(count):
                        p=packet(np.full(320,i+1,np.float32),0)
                        if not i:
                            p.userdata['status']='start'
                        state.queue.put(p)
                    spoken=[]
                    windows=[]
                    for _ in range((prefix+count+right+3)//4):
                        size=state.queue.qsize()
                        step(state)
                        self.assertEqual(state.queue.qsize(),max(0,size-4))
                        window=state.feat_queue.get_nowait().reshape(44,320)
                        windows.append(window)
                        for index in range(4):
                            frame=state.output_queue.get_nowait()
                            np.testing.assert_array_equal(window[30+index],frame.data)
                            if frame.type==0:
                                spoken.append(frame.data[0])
                                if len(spoken)==1:
                                    self.assertIn('_read_at',frame.userdata)
                        self.assertEqual(state.output_queue.qsize(),right)
                    self.assertEqual(spoken,list(range(1,count+1)))
                    self.assertEqual(windows[0][30+right+prefix,0],1)

    def test_future_samples_are_read_only_and_match_the_original_context(self):
        step = load_function('engine50.py', 'step_audio_packets50')
        state=asr(5)
        for i in range(12):
            state.queue.put(packet(np.full(320,i+1,np.float32),0))
        step(state)
        window=state.feat_queue.get_nowait().reshape(44,320)
        self.assertEqual(window[35:,0].tolist(),list(range(1,10)))
        self.assertEqual(state.queue.get_nowait().data[0],5)

    def test_fade_is_monotonic_and_speech_starts_at_full_strength(self):
        envelope=load_function('render50.py','_compute_batch_envelopes')
        for right in (5,10):
            state=asr(right)
            p=SimpleNamespace(opt=SimpleNamespace(r=right),asr=state,_post_speech_hold=0)
            a=envelope(p,[packet(state.preview_silence,1)]*right+[packet(state.preview_silence,0)])
            self.assertEqual(a,sorted(a))
            self.assertGreater(a[0],0)
            self.assertLess(a[0],.25)
            self.assertEqual(a[-1],1)
            self.assertEqual(p._post_speech_hold,30)
