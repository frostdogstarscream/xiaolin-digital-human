"""Exercise actual aiortc feedback/RTX framing, without sending to an endpoint."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from aiortc.rtp import RtpPacket
from aiortc import rtcrtpsender as rtc

from rtc_transport import RepairBudget, TransportPolicy, VideoPacer
from test_repair_burst import receiver, request


def harness(mode='limit', frames=64, *, route=3, slice_tcp=True, coalesce=True):
    pc, tx, seq, emitted = receiver("", frames)
    pc.video_pacer.detach(pc)
    VideoPacer.install(pc, tx, coalesce=coalesce, fine=True, smooth=True,
                       slice_tcp=slice_tcp, repair_budget=mode)
    time = [1.]
    p = pc.video_pacer
    p.clock = lambda: time[0]
    p.observe_path({"route_id": route})
    return pc, tx, seq, emitted, time


def originals(emitted):
    return [int.from_bytes(RtpPacket.parse(w).payload[:2], 'big') for w in emitted]


class RepairBudgetTests(unittest.IsolatedAsyncioTestCase):
    def check_window(self, p):
        w = p.snapshot()
        self.assertEqual(w['nack_requests'], w['history_misses'] + w['nack_coalesced'] +
                         w['rtx_first'] + w['rtx_repeat'])
        self.assertLessEqual(w['rtx_excess'], w['rtx_tcp_repeat'])
        self.assertLessEqual(w['rtx_tcp_repeat'], w['rtx_repeat'])
        self.assertEqual(w['rtx_skipped'], w['rtx_excess'] * w['rtx_limit'])
        return w

    async def test_first_repairs_always_go_through_even_with_empty_credit(self):
        pc, tx, seq, sent, time = harness()
        await request(tx, seq[:48])
        time[0] += .12
        await request(tx, seq)
        w = self.check_window(pc.video_pacer)
        self.assertEqual(originals(sent), seq[:48] + seq[:27] + seq[48:])
        self.assertEqual((w['rtx_first'], w['rtx_repeat'], w['rtx_skipped']), (64, 48, 21))
        self.assertEqual((w['rtx_tcp_bytes'], w['rtx_excess_bytes']), (48 * 1200, 21 * 1200))

    async def test_observe_is_byte_identical_to_current_and_has_no_side_effect(self):
        captures = []
        for mode in ('', 'observe'):
            pc, tx, seq, sent, time = harness(mode)
            for at in (1., 1.005, 1.125, 1.25, 1.75, 2.):
                time[0] = at
                await request(tx, seq)
            captures.append(sent)
            if mode:
                w = self.check_window(pc.video_pacer)
                self.assertGreater(w['rtx_excess'], 0)
                self.assertEqual((w['rtx_skipped'], w['nack_coalesced']), (0, 64))
            else:
                self.assertNotIn('rtx_limit', pc.video_pacer.snapshot())
        self.assertEqual(captures[0], captures[1])

    async def test_snapshot_does_not_restock_or_resend_suppressed_tags(self):
        pc, tx, seq, sent, time = harness()
        p = pc.video_pacer
        await request(tx, seq)
        time[0] = 1.125
        await request(tx, seq[:32])
        self.assertEqual(self.check_window(p)['rtx_skipped'], 5)
        self.assertEqual(self.check_window(p)['rtx_skipped'], 0)
        # Still the same path and clock, no new credit.
        p.observe_path({"route_id": 3, "rtt_ms": 50})
        await request(tx, seq[32:])
        self.assertEqual(self.check_window(p)['rtx_skipped'], 32)
        time[0] += .125
        await request(tx, seq[32:])
        self.assertEqual((len(sent), self.check_window(p)['rtx_skipped']), (64 + 27 + 7, 25))
        time[0] += .625
        await request(tx, seq)
        self.assertEqual(self.check_window(p)['rtx_skipped'], 37)

    async def test_no_tcp_no_extra_restrictions_or_payload_accounting(self):
        for route in (0, 1, 2, None):
            pc, tx, seq, sent, time = harness(route=route)
            await request(tx, seq)
            time[0] += .125
            await request(tx, seq)
            self.assertEqual(originals(sent), seq * 2)
            self.assertEqual(self.check_window(pc.video_pacer)['rtx_tcp_bytes'], 0)

    async def test_evidence_expiry_and_route_change_each_give_a_fresh_first_repair(self):
        for route in (None, 2, 3):
            pc, tx, seq, sent, time = harness()
            p = pc.video_pacer
            await request(tx, seq)
            time[0] = 1.2
            await request(tx, seq)
            self.assertEqual(self.check_window(p)['rtx_skipped'], 37)
            if route == 3:
                time[0] = 2.81
                await request(tx, seq)
                self.assertEqual(self.check_window(p)['rtx_skipped'], 0)
            else:
                p.observe_path({"route_id": route})
            p.observe_path({"route_id": 3})
            time[0] += .11
            await request(tx, seq)
            self.assertEqual(self.check_window(p)['rtx_tcp_repeat'], 0)
            self.assertEqual(originals(sent[-64:]), seq)
            time[0] += .11
            await request(tx, seq)
            self.assertEqual(self.check_window(p)['rtx_skipped'], 37)

    async def test_does_not_charge_misses_or_new_identity_even_on_sequence_wrap(self):
        pc, tx, seq, sent, time = harness()
        p = pc.video_pacer
        await request(tx, seq)
        time[0] = 1.3
        await request(tx, seq)
        self.check_window(p)
        history = tx._RTCRtpSender__rtp_history
        for s in seq:
            slot = s % rtc.RTP_HISTORY_SIZE
            old = history[slot]
            history[slot] = RtpPacket(payload_type=101, sequence_number=s, timestamp=321,
                                      ssrc=44, payload=b'n' * len(old.payload))
        await request(tx, seq)
        await request(tx, [seq[-1] + 1])
        w = self.check_window(p)
        self.assertEqual((w['history_misses'], w['rtx_first'], w['rtx_skipped']), (1, 64, 0))
        self.assertEqual(originals(sent[-64:]), seq)

    async def test_failure_does_not_promote_a_repeat_or_steal_another_peers_credit(self):
        pc, tx, seq, sent, time = harness()
        p = pc.video_pacer
        saved = p.send
        async def reject(packet):
            raise ConnectionError
        p.send = reject
        with self.assertRaises(ConnectionError):
            await request(tx, seq[:1])
        p.send = saved
        await request(tx, seq)
        self.assertEqual(self.check_window(p)['rtx_first'], 65)
        time[0] += .2
        await request(tx, seq)
        pc2, tx2, seq2, sent2, time2 = harness()
        await request(tx2, seq2)
        time2[0] += .2
        await request(tx2, seq2)
        self.assertEqual(len(sent), len(sent2))
        self.assertEqual(self.check_window(pc2.video_pacer)['rtx_skipped'], 37)

    async def test_route_changes_while_repair_is_in_flight(self):
        pc, tx, seq, sent, time = harness()
        p = pc.video_pacer
        saved = p.send
        async def change_path(packet):
            p.observe_path({"route_id": 2})
            p.observe_path({"route_id": 3})
            await saved(packet)
        p.send = change_path
        await request(tx, seq)
        p.send = saved
        time[0] += .2
        await request(tx, seq)
        self.assertEqual(self.check_window(p)['rtx_tcp_repeat'], 0)
        self.assertEqual(originals(sent), seq * 2)

    async def test_audio_and_live_video_are_never_queued_or_trimmed_and_detach_restores(self):
        pc, tx, seq, sent, time = harness()
        p = pc.video_pacer
        await request(tx, seq)
        time[0] += .125
        await request(tx, seq)
        before = len(sent)
        for ssrc in (44, 50, 56):
            raw = RtpPacket(payload_type=101, sequence_number=45, timestamp=431,
                            ssrc=ssrc, payload=b'audio-or-video').serialize()
            await tx.transport._send_rtp(raw)
            self.assertEqual(sent[-1], raw)
        self.assertEqual(len(sent), before + 3)
        p.detach(pc)
        self.assertFalse(hasattr(pc, 'video_pacer'))
        self.assertIsNone(p.repair_budget)
        await request(tx, seq)
        self.assertEqual(originals(sent[-64:]), seq)

    async def test_forty_bursts_low_rtt_and_continuous_path(self):
        # 64 packets of 1,200 B, then 39 NACK bursts at 125 ms intervals.
        # Includes fresh route feedback crossing several sample boundaries.
        original = None
        for route in (1, 2, 3):
            for mode in ('', 'observe', 'limit'):
                pc, tx, seq, sent, time = harness(mode, route=route)
                for i in range(40):
                    time[0] = 1. + i * .125
                    if i % 8 == 0:
                        pc.video_pacer.observe_path({'route_id': route, 'rtt_ms': 85})
                    await request(tx, seq)
                    if i % 8 == 0:
                        await asyncio.sleep(0)
                if original is None:
                    original = sent
                if mode:
                    w = self.check_window(pc.video_pacer)
                    self.assertEqual(w['rtx_first'], 64)
                    self.assertEqual(w['rtx_tcp_repeat'], 2496 if route == 3 else 0)
                    self.assertEqual(w['rtx_excess_bytes'], 2652000 if route == 3 else 0)
                if route == 3 and mode == 'limit':
                    self.assertEqual(len(sent), 350)
                    self.assertEqual(originals(sent[:64]), seq)
                else:
                    self.assertEqual(len(sent), 2560)
                    self.assertEqual(sent, original)
                pc.video_pacer.detach(pc)

    def test_clock_reversal_clears_previous_generation(self):
        b = RepairBudget('limit')
        old = b.generation
        self.assertFalse(b.skip(2., 3., (None, 1., old), True, b.CAPACITY))
        self.assertFalse(b.skip(1.5, 3., (None, 1., old), True, 1))
        self.assertIsNot(old, b.generation)
        self.assertEqual(b.credit, b.CAPACITY)

    def test_only_armed_for_an_isolated_validation_profile(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {'AVATAR_RTC_TRIAL': 'b3', 'AVATAR_RTC_SLICE': '1', 'AVATAR_RTC_REPAIR_BUDGET': 'limit'}
            def cfg(studio=True, **changes):
                return TransportPolicy.resolve(studio=studio, root=root, bundle_host=None,
                                               env=dict(env, **changes))
            self.assertNotIn('repair_budget', cfg().summary())
            (root/'.validating').touch()
            self.assertEqual(cfg().summary()['repair_budget'], 'limit')
            self.assertEqual(cfg(AVATAR_RTC_REPAIR_BUDGET='observe').repair_budget, 'observe')
            self.assertFalse(cfg(studio=False).repair_budget)
            self.assertFalse(cfg(AVATAR_RTC_TRIAL='').repair_budget)
            for k, v in (('SLICE','0'), ('REPAIR_BUDGET','yes'), ('TX_TRACE','1'), ('YIELD','1'),
                         ('MEDIA_CLOCK','1'), ('SMALL','1'), ('RATE_METER','1'), ('REPAIR_METER','1'),
                         ('BUFFER','fixed'), ('RELAY_RECOVERY','1'), ('MAIN','6800'), ('PLAYOUT_METER','1'),
                         ('REPAIR_BURST','yield')):
                with self.assertRaises(ValueError):
                    cfg(**{'AVATAR_RTC_' + k: v})
            (root/'activated.json').touch()
            self.assertFalse(cfg().repair_budget)
        for kwargs in ({'coalesce': False}, {'slice_tcp': False}):
            pc, *_ = harness(**kwargs)
            self.assertIsNone(pc.video_pacer.repair_budget)
        with self.assertRaises(ValueError):
            RepairBudget('other')
