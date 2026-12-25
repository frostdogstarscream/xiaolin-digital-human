import unittest
from rtc_interaction_audit import analyze, reconcile, sequence


def mock(mode):
    labels, roles = sequence(mode)
    n, wakes = len(roles), labels.count('wake')
    m = sum(a == 'followup' for a, _ in roles)
    return dict(passed=labels, meteredPlays=n+wakes, meteredVoice=n, remoteAudio=n,
                timingGaps=[], shortInputs=[], probe=dict(wakeChecks=wakes, wakeMs=[900]*wakes,
                wakeTrace=[{} for _ in range(wakes)], residualMs=[100]*m),
                interruptMs=[1500]*m, input=[dict(sendMs=1) for _ in roles],
                parts=[{} for _ in roles], reconnectMs=3200, idleChecks=[dict(seconds=47)],
                turns=[dict(firstMs=2000+i, asrMs=650, browserMs=260) for i in range(n)],
                shapes=[dict(part=clip if clip != 'intro' else 'year', n=11,
                     head=clip != 'intro', tail=clip != 'intro', open=False) for _, clip in roles],
                omittedPrefix=0, clipDelaysMs=[110, 165, 151], afterStopMs=[2004, 2006, 2008]), [
                dict(index=i+1, playback='playing', requests='first_pcm', tail_to_reply_ms=2000+i,
                     created_arrival_ms=200, pcm_arrival_ms=800, pcm_to_play_ms=290) for i in range(n)]


class VoiceAuditTests(unittest.TestCase):
    def test_all_registered_shapes(self):
        for mode, size in dict(edge=9, barge=9, phrases=11, idle=6, ordinary=6,
                               onset=3, reconnect=3).items():
            with self.subTest(mode=mode):
                r, v = mock(mode)
                events = reconcile(mode, r, v)
                self.assertEqual(len(events), size)
                self.assertEqual(events[0]['remainder_ms'], 0)
                self.assertEqual(events[0]['created_to_pcm_ms'], 600)
                for e in events:
                    if e['role'] != 'interrupted':
                        self.assertEqual(e['shape_ok'], 1)
                    else:
                        self.assertNotIn('shape_ok', e)

    def test_dialogue_has_more_voice_turns_than_clip_labels(self):
        r, v = mock('dialogue')
        self.assertEqual(r['passed'], ['wake', 'year', 'team', 'listen', 'stop', 'team', 'ask',
                                       'wakeask', 'joint', 'talk3', 'bye', 'wake', 'team'])
        r['interruptMs'] = [800, 900, 1000, 1100]
        events = reconcile('dialogue', r, v)
        self.assertEqual(len(events), 14)
        self.assertEqual([(e['turn'], e['clip'], e['command_to_notice_ms']) for e in events
                          if e['role'] == 'followup'],
                         [(5, 'team', 800), (7, 'team', 900), (9, 'year', 1000), (11, 'team', 1100)])
        self.assertEqual(events[-2]['shape_ok'], 0)
        self.assertEqual(events[-1]['role'], 'after_idle')
        r['interruptMs'].pop(1)
        with self.assertRaisesRegex(ValueError, 'interrupt_coverage'):
            reconcile('dialogue', r, v)

    def test_long_is_never_graded_on_the_short_clip_regex(self):
        r, v = mock('long')
        last = reconcile('long', r, v)[-1]
        self.assertEqual((last['role'], last['clip'], last['shape_ok']), ('manual', 'long', 0))
        for mode in ('relay', 'relay_tcp', 'calibrated', 'calibrated_rate'):
            self.assertEqual(len(reconcile(mode, *mock(mode))), 3)

    def test_followup_is_not_the_previous_intro(self):
        r, v = mock('edge')
        events = reconcile('edge', r, v)
        self.assertEqual([e['turn'] for e in events if e.get('interruption')], [5, 7, 9])
        self.assertEqual(events[6]['clip'], 'year')
        self.assertEqual(events[6]['planned_delay_ms'], 160)
        self.assertEqual(events[6]['clip_delay_ms'], 165)
        self.assertEqual(events[6]['first_ms'], 2006)
        self.assertEqual(events[6]['command_to_notice_ms'], 1500)

    def test_missing_or_extra_events_never_shift_alignment(self):
        for key in ['passed', 'turns', 'parts', 'shapes', 'input', 'interruptMs',
                    'afterStopMs', 'clipDelaysMs']:
            with self.subTest(key=key):
                r, v = mock('edge')
                r[key].pop(1)
                with self.assertRaises(ValueError):
                    reconcile('edge', r, v)
        r, v = mock('phrases')
        r['probe']['residualMs'].append(0)
        with self.assertRaisesRegex(ValueError, 'interrupt_coverage'):
            reconcile('phrases', r, v)

    def test_timing_cannot_be_borrowed(self):
        for k, bad in [('index', 4), ('tail_to_reply_ms', 2001), ('requests', 'pending'),
                       ('created_arrival_ms', 801), ('pcm_to_play_ms', float('nan'))]:
            r, v = mock('barge')
            v[0][k] = bad
            with self.assertRaises(ValueError):
                reconcile('barge', r, v)
        r, v = mock('edge')
        r['afterStopMs'][1] = 2005
        with self.assertRaisesRegex(ValueError, 'followup_order'):
            reconcile('edge', r, v)

    def test_wake_reconnect_standby_and_omission(self):
        for mode, drop in [('idle', 'idleChecks'), ('reconnect', 'reconnectMs'),
                           ('phrases', 'omittedPrefix'), ('onset', 'probe')]:
            r, v = mock(mode)
            del r[drop]
            with self.assertRaises(ValueError):
                reconcile(mode, r, v)

    def test_shape_failure_kept_without_free_text(self):
        r, v = mock('edge')
        r['shapes'][4]['part'] = 'private'
        w = dict(key='a', mode='edge', result=r, stats=dict(voice=dict(rows=v)))
        row = dict(slot='G1', run='a-edge', status='ok', mode='edge', arm='B')
        check = dict(slot='G1', run='a-edge', reason=None)
        tables = dict(runs=[row], checks=[check])
        coverage, events = analyze([w], tables)
        self.assertEqual(coverage[0]['outcome'], 'shape_review')
        self.assertEqual(coverage[0]['shape_review'], 1)
        self.assertNotIn('private', repr(events))
        row['integration'] = 'session'
        rejected, partial = analyze([w], tables)
        self.assertEqual((rejected[0]['outcome'], partial), ('original_review', []))
        del row['integration']
        r['turns'].pop()
        self.assertEqual(analyze([w], tables)[0][0]['outcome'], 'turn_coverage')
        self.assertEqual(analyze([w], tables)[1], [])
        check['reason'] = 'guard_stop'
        del w['result']
        self.assertEqual(analyze([w], tables)[0][0]['outcome'], 'original_review')
        check['slot'] = 'G2'
        with self.assertRaises(ValueError):
            analyze([w], tables)


if __name__ == '__main__':
    unittest.main()
