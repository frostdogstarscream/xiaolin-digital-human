import asyncio
import struct
import unittest
from types import SimpleNamespace as NS

from rtc_repair_lab import Loss, ReturnDelay, RepairTrial
from rtc_repair_audit import injection
from rtc_repair_series import plan


def packet(stream=2, pt=102, prefix=128):
    return struct.pack('!BBHII', prefix, pt, 0, 0, stream)


class Tests(unittest.TestCase):
    def armed(self, fault='both'):
        loss = Loss(fault)
        loss.bind(NS(_ssrc=1), NS(_ssrc=2, _rtx_ssrc=3))
        self.assertFalse(loss.discard(12, packet()))
        loss.begin(15)
        return loss

    def test_real_video_only(self):
        loss = self.armed()
        self.assertFalse(loss.discard(16.998, packet()))
        for data in (packet(1), packet(3), packet(2, 205), packet(2, 102, 0), b'x', packet(5)):
            self.assertFalse(loss.discard(17, data))
        self.assertTrue(loss.discard(17, packet()))
        self.assertEqual((loss.video, loss.rtx, loss.events[0]['removed']), (2, 1, 1))

    def test_boundary_and_counts(self):
        for name, n in [('clean', 0), ('delay', 0), ('both', 48), ('burst', 48), ('light', 8)]:
            loss = self.armed(name)
            for start in (17, 23, 29, 35):
                drops = sum(loss.discard(start+i/1000, packet()) for i in range(55))
                self.assertEqual(drops, n if start < 35 else 0)
            self.assertEqual(loss.video, 220)

    def test_id_collision(self):
        loss = Loss('both')
        with self.assertRaises(ValueError):
            loss.bind(NS(_ssrc=1), NS(_ssrc=1, _rtx_ssrc=3))
        with self.assertRaises(ValueError):
            loss.begin(1)

    def test_cannot_arm_twice(self):
        with self.assertRaises(ValueError):
            self.armed().begin(20)

    def test_slices(self):
        with self.assertRaises(ValueError):
            RepairTrial('B', 'direct', 'both')
        with self.assertRaises(ValueError):
            RepairTrial('A', 'tcp', 'both').validate(NS(mode='tcp', duration=200))

    def test_predeclared(self):
        reg = plan()
        self.assertEqual(len(reg), 86)
        self.assertEqual(len(set(x['slot'] for x in reg)), 86)
        main = reg[6:]
        scenes = []
        for i in range(0, 80, 4):
            block = main[i:i+4]
            self.assertEqual(''.join(p['arm'] for p in block), 'ABBA')
            pair, = set((p['mode'], p['fault']) for p in block)
            scenes.append(pair)
        self.assertEqual(scenes, list(reversed(scenes)))

    def test_missing_events_and_bad_delay(self):
        item = plan()[1]
        r = dict(budget='limit', fault='both', video=900, rtx=180, events=[],
                 feedback=dict(seen=103, sent=100, overflow=0, peak=512, remaining=3,
                               floor_ms=150, peak_ms=163))
        data = dict(repair=r, turn=dict(inbound=120))
        with self.assertRaises(ValueError):
            injection(data, item)
        r.update(events=[dict(due=t, first=t+.1, last=t+40, removed=48) for t in (2000,8000,14000)])
        self.assertEqual(injection(data, item)['removed'], 144)
        for name, value in (('sent', 21), ('overflow', 1), ('floor_ms', 149), ('peak', 524289)):
            with self.assertRaises(ValueError):
                injection(dict(data, repair=dict(r, feedback=dict(r['feedback'], **{name:value}))), item)

    def test_immediate_return(self):
        out = []
        q = ReturnDelay(0, out.append)
        q.push(b'one')
        q.close()
        q.push(b'two')
        self.assertEqual(out, [b'one'])
        self.assertEqual(q.report()['remaining'], 0)


class DelayTests(unittest.IsolatedAsyncioTestCase):
    async def test_delay_and_close(self):
        out = []
        q = ReturnDelay(25, out.append)
        for i in range(17):
            q.push(bytes([i]))
        self.assertFalse(out)
        await asyncio.sleep(.055)
        self.assertEqual(out, [bytes([i]) for i in range(17)])
        q.push(b'held')
        timer = q.timer
        q.close()
        self.assertTrue(timer.cancelled())
        self.assertEqual(q.report()['remaining'], 1)
        self.assertGreaterEqual(q.report()['floor_ms'], 25)
        self.assertFalse(q.pending)

    async def test_caps(self):
        for length, limit in [(1, 512), (16384, 32)]:
            q = ReturnDelay(150, self.fail)
            for i in range(limit+1):
                q.push(bytes(length))
            self.assertEqual(q.overflow, 1)
            q.close()
            self.assertEqual(q.report()['remaining'], limit)


class AuditTests(unittest.TestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from rtc_repair_series import FILES, kit
        self.root = TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.folder = Path(self.root.name)
        self.pins = dict.fromkeys(FILES, 'a'*64)
        self.pins.update(kit.MEDIA)

    def put(self, i, **extra):
        import json
        item = plan()[i]
        name = item['slot']
        r = dict(item=item, slot=name, start=100+30*i, elapsed=21,
                 rc=1, files=self.pins, data=dict(stage='ice'))
        r.update(extra)
        (self.folder/(name+'.json')).write_text(json.dumps(r), encoding='utf8')

    def read(self):
        from hashlib import sha256
        import json
        from rtc_repair_audit import evidence
        recipe = sha256(json.dumps(self.pins, sort_keys=True).encode()).hexdigest()
        rows, _ = evidence(self.folder, plan(), recipe)
        return rows

    def test_record_failures_and_missing_slots(self):
        from rtc_repair_audit import contrasts
        self.put(0)
        rows = self.read()
        self.assertEqual(rows[0]['state'], 'failed')
        self.assertEqual(rows[1]['state'], 'missing')
        pairs = contrasts(rows)
        self.assertEqual(len(pairs), 20)
        self.assertTrue(all(p['state'] == 'incomplete' for p in pairs))

    def test_missing_attempt(self):
        self.put(1)
        with self.assertRaises(ValueError):
            self.read()

    def test_overlapping_records(self):
        self.put(0)
        self.put(1, start=120)
        with self.assertRaises(ValueError):
            self.read()

    def test_changed_pin(self):
        self.put(0, files=dict(self.pins, **{'rtc_transport.py':'b'*64}))
        with self.assertRaises(ValueError):
            self.read()

    def test_wrong_fault(self):
        self.put(1, item=dict(plan()[1], fault='light'))
        self.put(0)
        with self.assertRaises(ValueError):
            self.read()

    def test_private_data(self):
        self.put(0, data={'sdp': 'fixture'})
        with self.assertRaises(ValueError):
            self.read()
