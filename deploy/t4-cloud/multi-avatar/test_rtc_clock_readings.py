"""Preserve a failed order verdict, prove it, never sort or infer missing times."""
import copy
import json
import unittest

import rtc_clock_readings as grid
import rtc_clock_review as audit
import rtc_media_clock as clock
from rtc_repair_series import register, specification
from rtc_lab_series import screening


class ReadingsTest(unittest.TestCase):
    def source(self):
        phase = clock.MASK - 302
        limits = dict(clock_audio_units=105, clock_video_units=105, clock_faults=0,
                      clock_bound=1, clock_audio_phase=phase, clock_video_phase=phase-106)
        raw = dict(errors=0, invalid=0, changed=0, overflow=0, missing=0,
                   audio=[[(phase+n*960)&clock.MASK, 100+n*20, 103+n*20, n%2] for n in range(104)],
                   video=[[n, 110+n*20, 111+n*20, (phase-106+n*1800)&clock.MASK, 102+n*20]
                          for n in range(102)])
        return raw, limits

    def record(self, raw, state):
        stripped = {k:v for k,v in state.items() if not k.endswith('_phase')}
        payload = dict(clock_readings=grid.keep(raw, state), sender=[stripped],
                       frames=[r[:3] for r in raw['video']])
        frames = [dict(frame=k, presentation_ms=u, display_ms=t) for k,u,t in payload['frames']]
        try:
            joined = clock.join(raw, [state], frames)
        except ValueError as exc:
            payload['metrics'] = dict(clock_result='invalid', reason=str(exc))
        else:
            payload['joined'] = joined
            payload['metrics'] = clock.metrics(joined, len(frames))
        screening(payload)
        return json.loads(json.dumps(payload))

    def test_roundtrip(self):
        raw, state = self.source()
        original = copy.deepcopy(raw)
        payload = self.record(raw, state)
        self.assertEqual(raw, original)
        self.assertEqual(payload['metrics']['clock_result'], 'observed')
        stats, failures = audit.review(payload)
        self.assertEqual(stats['grid_defects'], 0)
        self.assertFalse(failures)
        card = payload['clock_readings']['readings']
        self.assertEqual([a[0] for a in card['audio']], list(range(104)))
        self.assertEqual([v[3] for v in card['video']], list(range(102)))
        self.assertNotIn('phase', json.dumps(payload))

    def test_counted_missing(self):
        raw, state = self.source()
        raw['video'][10][4] = None
        payload = self.record(raw, state)
        self.assertEqual(audit.review(payload)[0]['grid_issue'], 'missing_count')
        raw['missing'] = 1
        valid = self.record(raw, state)
        self.assertEqual(audit.review(valid)[0]['grid_issue'], '')
        self.assertEqual(valid['joined'][10]['reason'], 'no_video_source')

    def test_preserve_rejections(self):
        for offset, field, reason in ((0, 0, 'unit_repeat'), (-960, 0, 'unit_reverse'),
                                      (0, 1, 'source_tie'), (-1, 1, 'source_reverse'),
                                      (-1, 2, 'read_reverse')):
            raw, state = self.source()
            if field == 2:
                raw['audio'][7][2] += 21
            raw['audio'][8][field] = raw['audio'][7][field] + offset
            payload = self.record(raw, state)
            self.assertNotIn('joined', payload)
            self.assertEqual(payload['metrics']['reason'], 'audio_order')
            stats, issues = audit.review(payload)
            self.assertEqual(stats[reason], 1)
            self.assertEqual(issues[0]['right_index'], 8)
            self.assertIn(reason, issues[0]['reason'])

    def test_cannot_repair_invalid_clock(self):
        raw, state = self.source()
        raw['audio'][8][1] = raw['audio'][7][1]
        payload = self.record(raw, state)
        payload['joined'] = []
        with self.assertRaises(ValueError):
            audit.review(payload)

    def test_tamper(self):
        payload = self.record(*self.source())
        for f in (lambda d: d['joined'][1].update(audio_before=778),
                  lambda d: d['metrics'].update(clock_result='partial'),
                  lambda d: d['sender'][0].update(clock_audio_units=500),
                  lambda d: d['clock_readings']['readings']['audio'].pop(),
                  lambda d: d['clock_readings']['readings'].update(uri='other')):
            v = copy.deepcopy(payload)
            f(v)
            with self.assertRaises(ValueError):
                audit.review(v)

    def test_no_extraneous_data(self):
        for value in ([], [1, 'x', 2, 0], [1, 2, 4, False], [1, 2, 4, 0, 7]):
            raw, state = self.source()
            raw['audio'][2] = value
            with self.assertRaises(ValueError):
                grid.keep(raw, state)

    def test_plan(self):
        self.assertEqual(len(grid.plan()), 71)
        for x in grid.plan():
            self.assertTrue(grid.source(x)['slot'].startswith('C'))
        for row in (grid.speech.plan()[0], dict(grid.plan()[0], seconds='1')):
            with self.assertRaises(ValueError):
                grid.source(row)
        self.assertTrue(register('speech').startswith('slot,'))
        self.assertEqual(len(specification('readings')[1]), 33)
        self.assertNotIn('rtc_clock_readings.py', specification('speech')[1])

    def test_preflight(self):
        row = dict(arm='B', mode='weak', state='measured', grid_defects=0, tap_drift_ms=10)
        self.assertTrue(audit.control_ok(row))
        for change in (dict(grid_defects=1), dict(grid_issue='audio_order'), dict(state='partial'),
                       dict(tap_drift_ms=81), dict(state='missing')):
            self.assertFalse(audit.control_ok(dict(row, **change)))
