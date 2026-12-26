import copy
import json
from pathlib import Path
import tempfile
import unittest

import rtc_standby_audit as audit
from test_rtc_outage_audit import attempt

PLAN = Path(__file__).resolve().parents[3] / "docs/avatar-engine-rtc-b4143-locked.csv"


def media(start=3000, stop=21250):
    return [[i+1, t, t-20, 2, t+10] for i, t in enumerate(range(start, stop+1, 20))]


def session():
    row = audit.schedule(PLAN, 'N')[2]
    assert row['case'] == 'blink' and row['arm'] == 'A'
    events = attempt('blink', 'A')
    events[0]['routeReads'] = [dict(at=2800, count=1, state='succeeded', dtls='connected',
                                     same=True, bound=True, candidate='match', nominated=True)]
    server = dict(guarded=dict(version=1, model=0, external=0), provider=False, gpu=[0, 1000, 20],
                  fps=50, restart=0, proof=False, protection=False,
                  site_ok=True, trial_idle=True, render_ok=True, relay=True, slice=True)
    site = dict(site="222222222222", tests=0, restarts=0, gpu="0, Tesla T4, 600", env=True)
    site['site idle'] = True
    report = dict(width=1080, height=1920, overflow=0, idle=True, connected=True, visible=True,
                  endpoint=True, route='direct', counters=dict(model=0, text=0, failures=0, mic=1),
                  gateway=dict(h264=True, listening=True, micBytes=480000, model=0, external=0),
                  video=dict(codec='video/h264', frameWidth=1080, frameHeight=1920, framesDecoded=913,
                             packetsReceived=600, bytesReceived=999000),
                  audio=dict(codec='audio/opus', packetsReceived=900, bytesReceived=40000),
                  events=events, frames=media())
    observations = dict(id=dict(site=site, slot=row['slot'], fixture=audit.FIXTURES['N']),
                        after=dict(site=site.copy()), pre=copy.deepcopy(server), post=server,
                        watch=dict(safe=True, busy=False, parallel=False, signals=16, elapsed=23.5),
                        forward=dict(opened=4, closed=4, active=0, pending=0, opening_failed=0, io_failed=0),
                        nic=dict(before=12, after=12, bytes=1500000, exitCode=0),
                        browser=dict(stage='complete', errors=0, refused=0, version='1.2.3.4', report=report))
    return row, observations


class StandbyAudit(unittest.TestCase):
    def test_slots(self):
        for stage, n, pilot in [('G', 56, 8), ('N', 42, 6)]:
            rows = audit.schedule(PLAN, stage)
            self.assertEqual(len(rows), n)
            self.assertEqual(sum(r['phase'] == 'pilot' for r in rows), pilot)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'changed.csv'
            path.write_bytes(PLAN.read_bytes().replace(b'none', b'live'))
            with self.assertRaises(ValueError):
                audit.schedule(path, 'G')

    def test_alternate_routes(self):
        from test_rtc_path_trial_audit import recording
        from test_rtc_refresh_audit import read
        for row in audit.schedule(PLAN, 'G')[:8]:
            case, arm = row['case'], row['arm']
            events = recording(case, True)
            for e in events:
                if e['data']:
                    e.update(refresh=arm == 'B', reads=[] if case == 'held' else [read(e['checkedMs'])])
            route = audit.ROUTES[row['required_route']]
            checks, peers = audit.proof(events, row, route)
            self.assertEqual(checks['outcome'], 'as_planned')
            self.assertEqual(checks['checks'], 2)
            self.assertEqual(len(peers), 1 if case == 'held' else 2)
            with self.assertRaises(ValueError):
                audit.proof(events, row, 'udp' if route != 'udp' else 'tcp')
            events[0]['probe'] = True
            with self.assertRaises(ValueError):
                audit.proof(events, row, route)

    def test_single_peer(self):
        row, data = session()
        record = audit.validate_session(row, data)
        self.assertEqual(record['gate'], 'measured')
        self.assertEqual(record['steady_fps'], 50)
        self.assertEqual(record['stall_count'], 0)
        self.assertEqual(record['transitions'], 0)
        self.assertNotIn('questions', record)
        self.assertNotIn('site', record)

    def test_elapsed_gap_remains(self):
        peers = attempt('linger', 'B')
        series = media(stop=9180) + media(start=14200)
        result = audit.presentation(series, peers)
        self.assertAlmostEqual(result['steady_fps'], 50)
        self.assertLess(result['window_fps'], 38)
        self.assertEqual(result['stall_ms'], 5020)
        self.assertEqual(result['steady_stall_ms'], 0)
        self.assertEqual(result['switch_gap_ms'], 5020)

    def test_callback_skip_not_frame_loss(self):
        series = media()
        del series[10:20]
        result = audit.presentation(series, attempt('blink', 'B'))
        self.assertEqual(result['missed_callbacks'], 10)
        self.assertLess(result['callback_fps'], 50)
        self.assertEqual(result['steady_fps'], 50)
        self.assertEqual(result['steady_stalls'], 1)
        self.assertEqual(result['steady_stall_ms'], 220)

    def test_evidence_is_mandatory(self):
        row, data = session()
        for key, field, bad in [('watch', 'safe', False), ('watch', 'signals', 1), ('post', 'provider', True),
                                ('pre', 'proof', True), ('post', 'trial_idle', False), ('post', 'restart', 1),
                                ('pre', 'guarded', dict(version=1, external=1, model=0)),
                                ('post', 'guarded', dict(version=1, external=0, model=1)),
                                ('pre', 'gpu', [1]), ('forward', 'active', 1), ('forward', 'opened', 1),
                                ('browser', 'errors', 2), ('browser', 'stage', 'navigation'),
                                ('nic', 'bytes', 5000), ('nic', 'after', 10)]:
            with self.subTest(key=key, field=field), self.assertRaises(ValueError):
                clone = {**data, key: {**data[key], field: bad}}
                audit.validate_session(row, clone)

    def test_invalid_frame_or_peer(self):
        row, data = session()
        report = data['browser']['report']
        for field, value in [('width', 720), ('route', 'tcp'), ('endpoint', False), ('connected', False),
                             ('overflow', 1), ('audio', {}), ('gateway', dict(h264=False)), ('idle', False),
                             ('events', []), ('frames', media()[:-28]), ('frames', media()[::-1]),
                             ('frames', media()[:155] + media()[153:])]:
            with self.subTest(field=field), self.assertRaises((KeyError, ValueError)):
                data['browser']['report'] = {**report, field: value}
                audit.validate_session(row, data)

    def test_missing_sidecar_does_not_pass(self):
        row, data = session()
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / row['slot']
            folder.mkdir()
            self.assertEqual(audit.read(folder, row)['gate'], 'review')
            for key, value in data.items():
                (folder / (key+'.json')).write_text(json.dumps(value), encoding='utf8')
            self.assertEqual(audit.read(folder, row)['gate'], 'measured')
            (folder / 'post.json').write_text('{"guarded":', encoding='utf8')
            self.assertEqual(audit.read(folder, row)['gate'], 'review')
