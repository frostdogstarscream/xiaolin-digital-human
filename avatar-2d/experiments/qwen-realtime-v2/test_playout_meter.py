"""Receiver-only observations cannot change the validated playback policy."""
import ast
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from performance_monitor import PerformanceMonitor
from rtc_transport import TransportPolicy


def base():
    return dict(window_ms=1000,framesDecoded=50,playout_meter=1,playout_epoch=2,
                playout_sequence=19,playout_idle=1,playout_playing=1,
                audio_emitted=48000,video_emitted=50,audio_concealed=20,audio_silent=8,
                audio_buffer_us=92000,video_buffer_us=100001,playout_after_ms=60,
                audio_target_us=68000,video_target_us=220000,
                audio_minimum_us=60000,video_minimum_us=78000)


class MeterTests(unittest.IsolatedAsyncioTestCase):
    def test_isolation_and_no_implicit_trial(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            def load(studio=True,**extra):
                env={'AVATAR_RTC_TRIAL':'b3','AVATAR_RTC_SLICE':'1','AVATAR_RTC_PLAYOUT_METER':'1'}
                env.update({'AVATAR_RTC_'+k:v for k,v in extra.items()})
                return TransportPolicy.resolve(bundle_host=None,studio=studio,env=env,root=root)
            self.assertNotIn('playout_meter',load().summary())
            (root/'.validating').touch()
            self.assertNotIn('playout_meter',load(False).summary())
            self.assertNotIn('playout_meter',load(TRIAL='smooth').summary())
            baseline=load(PLAYOUT_METER='')
            self.assertEqual(load().summary(),dict(baseline.summary(),playout_meter=True))
            self.assertEqual(load().playout_ms,60)
            for k,v in (('SLICE',''),('PLAYOUT_METER','true'),('MAIN','6800'),('RELAY_START','5m'),
                        ('MEDIA_CLOCK','1'),('REPAIR_METER','1'),('RATE_METER','1'),('SMALL','1'),
                        ('YIELD','1'),('TX_TRACE','1'),('BUFFER','fixed'),('RELAY_RECOVERY','1')):
                with self.assertRaises(ValueError):
                    load(**{k:v})
            (root/'activated.json').touch()
            self.assertFalse(load().playout_meter)

    async def test_browser_config_only_on_loopback(self):
        # Extract the actual handler without loading model providers or network code.
        tree=ast.parse(Path(__file__).with_name('gateway50.py').read_text(encoding='utf8'))
        cls,=[e for e in tree.body if isinstance(e,ast.ClassDef)and e.name=='Gateway']
        method,=[e for e in cls.body if isinstance(e,ast.AsyncFunctionDef)and e.name=='rtc_config']
        scope={'web':SimpleNamespace(json_response=lambda data:data),'cloud_runtime':None}
        exec(compile(ast.Module(body=[method],type_ignores=[]),'<isolated rtc_config>','exec'),scope)
        for trial,on,remote,active in [('b3',True,'127.0.0.1',True),('b3',True,'192.0.2.1',False),
                                      ('b3',False,'127.0.0.1',False),('',True,'127.0.0.1',False)]:
            policy=TransportPolicy(trial=trial,playout_meter=on,frame_pairs=True,wake_delivery=True)
            data=await scope['rtc_config'](SimpleNamespace(transport=policy),SimpleNamespace(remote=remote))
            self.assertIs(data.get('playoutMeter'),True if active else None)
            self.assertIs(data.get('framePairs'),True if active else None)
            self.assertIs(data.get('wakeDelivery'),True if active else None)

    def test_wake_delivery_is_separate_and_validation_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def resolve(**extra):
                env = dict(AVATAR_RTC_TRIAL='b3', AVATAR_RTC_SLICE='1',
                           AVATAR_RTC_PLAYOUT_METER='1', AVATAR_RTC_WAKE_DELIVERY='1')
                env.update(extra)
                return TransportPolicy.resolve(bundle_host=None, studio=True, env=env, root=root)
            self.assertFalse(resolve().wake_delivery)
            (root/'.validating').touch()
            plain = resolve(AVATAR_RTC_WAKE_DELIVERY='')
            self.assertEqual(resolve().summary(), dict(plain.summary(), wake_delivery=True))
            self.assertEqual(resolve().playout_ms, plain.playout_ms)
            self.assertFalse(resolve().frame_pairs)
            for extra in [dict(AVATAR_RTC_SLICE=''), dict(AVATAR_RTC_PLAYOUT_METER=''),
                          dict(AVATAR_RTC_WAKE_DELIVERY='true')]:
                with self.assertRaises(ValueError):
                    resolve(**extra)
            (root/'activated.json').touch()
            self.assertFalse(resolve().wake_delivery)

    def test_pair_trial_needs_all_switches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def resolve(**settings):
                env = dict(AVATAR_RTC_TRIAL='b3', AVATAR_RTC_SLICE='1',
                           AVATAR_RTC_PLAYOUT_METER='1', AVATAR_RTC_FRAME_PAIRS='1')
                env.update(settings)
                return TransportPolicy.resolve(bundle_host=None, studio=True, env=env, root=root)
            self.assertNotIn('frame_pairs', resolve().summary())
            (root/'.validating').touch()
            self.assertIs(resolve().summary()['frame_pairs'], True)
            self.assertNotIn('frame_pairs', resolve(AVATAR_RTC_FRAME_PAIRS='').summary())
            for patch_value in (dict(AVATAR_RTC_PLAYOUT_METER=''), dict(AVATAR_RTC_FRAME_PAIRS='true'),
                                dict(AVATAR_RTC_SLICE=''), dict(AVATAR_RTC_RELAY_RECOVERY='1')):
                with self.assertRaises(ValueError):
                    resolve(**patch_value)
            (root/'activated.json').touch()
            self.assertNotIn('frame_pairs', resolve().summary())

    def test_pair_trace_only_in_armed_validation_with_valid_meter(self):
        trace = dict(callbacks=2, intervals=1, invalid=0, gaps=1, overflow=0,
                     events=[[2, 1, 190000, 240000, 3000]])
        for server, meter, valid, sequence, expected in (
                (True, True, True, 4, True), (False, True, True, 4, False),
                (True, False, True, 4, False), (True, True, False, 4, False),
                (True, True, True, None, False), (1, True, True, 4, False)):
            p = PerformanceMonitor('unused')
            with patch('performance_monitor.enqueue') as sink:
                p.observe(dict(base(), frame_pairs=trace, playout_sequence=sequence),
                          validation=valid, pc=None, playout_meter=meter, frame_pairs=server)
            row = sink.call_args.args[1]
            self.assertEqual(row.get('frame_pairs'), trace if expected else None)
            if expected:
                self.assertIsNot(row['frame_pairs']['events'][0], trace['events'][0])

    def test_pair_trace_is_strictly_bounded_and_numeric(self):
        parse = PerformanceMonitor.frame_pairs
        first = dict(callbacks=2, intervals=1, invalid=0, gaps=1, overflow=0,
                     events=[[1, 2, 200000, None, None]])
        self.assertEqual(parse({'frame_pairs': first}), {'frame_pairs': first})
        self.assertEqual(parse({}), {})
        for patch_value in (dict(callbacks=True), dict(callbacks=4097), dict(overflow=2),
                            dict(invalid=2), dict(intervals=0), dict(peer='forbidden'),
                            dict(events=[[1, 2, 230000, 100000, 100]]),
                            dict(events=[[0, 1, 190000, None, None]]),
                            dict(events=[[1, 1, 119999, None, None]]),
                            dict(events=[[1, 1, 180000, 'secret', False]]),
                            dict(events=[[1, 1, 180000, 60000001, 4]]),
                            dict(events=[[1, 1, 190000, 3, None]] * 9)):
            value = dict(first, **patch_value)
            self.assertEqual(parse({'frame_pairs': value}), {'frame_pairs_invalid': 1})

    def test_bad_pairs_do_not_suppress_safe_media_feedback(self):
        p = PerformanceMonitor('unused')
        with patch('performance_monitor.enqueue') as sink:
            p.observe(dict(base(), frame_pairs={'id': 'forbidden'}), validation=True,
                      pc=None, playout_meter=True, frame_pairs=True)
        row = sink.call_args.args[1]
        self.assertEqual((row['frame_pairs_invalid'], row['framesDecoded']), (1, 50))
        self.assertNotIn('forbidden', str(row))

    def test_validation_flag_and_server_option_both_required(self):
        for server,validation,expect in [(False,False,False),(True,False,False),(False,True,False),
                                         (True,True,True),('1',True,False)]:
            p=PerformanceMonitor('unused')
            with patch('performance_monitor.enqueue')as sink:
                p.observe(dict(base(),ssrc=8,user_id=432,unknown='data'),validation=validation,
                          playout_meter=server)
            row,=p.windows
            self.assertEqual('audio_buffer_us'in row,expect)
            self.assertEqual('playout_meter'in row,expect)
            self.assertNotIn('user_id',row)
            self.assertNotIn('ssrc',row)
            self.assertNotIn('unknown',row)
            self.assertEqual(row['state'],'receiving')
            self.assertEqual('video_target_us' in sink.call_args.args[1],expect)

    def test_numeric_limits_and_zero_are_distinct_from_observation_gaps(self):
        parse=PerformanceMonitor.playout_metrics
        for k,v in [('playout_meter',True),('playout_meter',2),('playout_epoch',0),('playout_sequence',None),
                    ('playout_idle',2),('playout_playing',False)]:
            self.assertEqual(parse(dict(base(),**{k:v})),{})
        info=parse(dict(base(),playout_before_ms=65,playout_after_ms=120,video_emitted=0,audio_emitted=0,
                        audio_concealed=11,audio_silent=20,audio_removed=0,audio_inserted=-1,audio_clock_hz=0))
        for k in ('video_buffer_us','audio_minimum_us','audio_target_us','playout_before_ms',
                  'audio_silent','audio_inserted','audio_clock_hz'):
            self.assertNotIn(k,info)
        self.assertEqual((info['playout_after_ms'],info['audio_removed'],info['video_emitted']),(120,0,0))
        for value in (False,0.1,'1',-1,60000001):
            self.assertNotIn('video_buffer_us',parse(dict(base(),video_buffer_us=value)))

class FeedbackTests(unittest.TestCase):
    @staticmethod
    def record(**changes):
        data = dict(base(), freezeCount=2, freeze_ms=578, freeze_first=2, freeze_total=5,
                    freeze_total_ms=1377, feedback_withheld=1)
        data.update(changes)
        return data

    def test_active_meter_only_and_no_extra_messages(self):
        for active, validation in [(True, True), (False, True), (True, False)]:
            p = PerformanceMonitor("unused")
            with patch("performance_monitor.enqueue") as sink:
                p.observe(self.record(ssrc=3, text='omitted'), validation=validation,
                          playout_meter=active)
            sink.assert_called_once()
            row = sink.call_args.args[1]
            self.assertEqual(("freeze_total" in row), active and validation)
            self.assertNotIn("ssrc", row)
            self.assertNotIn("text", row)
            self.assertEqual((row["freezeCount"], row["freeze_ms"]), (2, 578))

    def test_reject_inconsistent_or_incomplete_sets_without_hiding_other_data(self):
        for key, values in {
            "freeze_total": [None, True, 2.0, "27", 1, 170003],
            "freeze_total_ms": [577, 1020579, -1],
            "freeze_first": [1, 0, 20, 19, True],
            "feedback_withheld": [-1, 18, .5],
            "freeze_ms": [None, True, 60001],
            "freezeCount": [None, False, 10001],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    row = PerformanceMonitor.playout_metrics(self.record(**{key: value}))
                    self.assertFalse(set(row).intersection({
                        'feedback_withheld', 'freeze_total_ms', 'freeze_total', 'freeze_first'}))
                    self.assertEqual(row["video_emitted"], 50)

    def test_rejected_server_window_and_strict_current_counter_are_distinct(self):
        p = PerformanceMonitor("unused")
        with patch("performance_monitor.enqueue") as sink, \
             patch("performance_monitor.time.monotonic", side_effect=[1.0, 1.1, 2.0]):
            for step in range(3):
                p.observe(self.record(playout_sequence=2 + step, freeze_total=2 * (1 + step),
                                      freeze_total_ms=578 * (step + 1), feedback_withheld=0),
                          validation=True, playout_meter=True)
        self.assertEqual(sink.call_count, 2)
        self.assertEqual([r["playout_sequence"] for r in p.windows], [2, 4])
        self.assertEqual([r["freeze_total"] for r in p.windows], [2, 6])
        self.assertEqual([r["freezeCount"] for r in p.windows], [2, 2])
        self.assertEqual([r["feedback_withheld"] for r in p.windows], [0, 0])
