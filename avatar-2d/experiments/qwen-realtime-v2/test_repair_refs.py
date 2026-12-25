"""Identity-only bookkeeping for completed video retransmissions."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import weakref

from aiortc import rtcrtpsender as rtc
from aiortc.rtp import RtpPacket

from probe_repair_refs import create_peer, measure, replay, request, track
from rtc_transport import TransportPolicy, VideoPacer


class RepairReferenceTests(unittest.IsolatedAsyncioTestCase):
    def test_only_unactivated_studio_and_slice_can_opt_in(self):
        with tempfile.TemporaryDirectory() as root:
            opt = dict(root=Path(root), bundle_host="example.test", studio=True)
            env = dict(AVATAR_RTC_TRIAL="b3", AVATAR_RTC_SLICE="1")
            flag = "AVATAR_RTC_REPAIR_REFS"
            def settings(**change):
                return TransportPolicy.resolve(**opt, env={**env, flag: "weak", **change})
            self.assertNotIn("repair_refs", settings().summary())
            (Path(root)/".validating").touch()
            self.assertEqual(settings().summary()["repair_refs"], "weak")
            self.assertEqual(settings(**{flag:"strong"}).repair_refs, "strong")
            self.assertNotIn("repair_refs", settings(**{flag:""}).summary())
            for other, val in (("REPAIR_REFS", "1"), ("SLICE", "0"), ("REPAIR_BUDGET", "limit"),
                               ("INITIAL_ROUTE", "early"), ("REPAIR_BURST", "observe"),
                               ("REPAIR_METER", "1"), ("RELAY_RECOVERY", "1"),
                               ("TX_TRACE", "1"), ("BUFFER", "1"), ("RATE_METER", "1"),
                               ("OPUS", "guard"), ("MEDIA_CLOCK", "1"), ("SMALL", "1")):
                with self.subTest(other=other), self.assertRaises(ValueError):
                    settings(**{"AVATAR_RTC_"+other: val})
            opt["studio"] = False
            self.assertFalse(settings().repair_refs)
            opt["studio"] = True
            (Path(root)/"activated.json").touch()
            self.assertFalse(settings().repair_refs)

    async def test_rollover_releases_old_payload_without_a_wire_change(self):
        base, strong, weak = (await replay(("", "strong", "weak")))[:3]
        self.assertEqual(strong["rtx_ref_stale"], 128)
        self.assertEqual(strong["rtx_ref_bytes"], 1200*128)
        self.assertFalse(strong["rtx_ref_expired"])
        self.assertEqual(weak["rtx_ref_expired"], 128)
        self.assertEqual(weak["rtx_ref_slots"], 128)
        self.assertEqual(weak["rtx_ref_stale"], 0)
        self.assertEqual(weak["rtx_ref_bytes"], 0)
        self.assertFalse(any(k.startswith("rtx_ref_") for k in base))

    async def test_identity_expires_independently_of_same_seq_and_live_other_owner(self):
        pc, tx, seq, data, now = create_peer("weak", 1)
        h = tx._RTCRtpSender__rtp_history
        old = next(iter(h.values()))
        await request(tx, seq)
        current = RtpPacket(payload_type=101, sequence_number=seq[0], timestamp=120,
                            ssrc=44, payload=b"b")
        h[seq[0] % rtc.RTP_HISTORY_SIZE] = current
        # The other owner keeps the old object alive. It must never suppress a new one.
        stale = pc.video_pacer.snapshot()
        self.assertEqual(stale["rtx_ref_stale"], 1)
        self.assertEqual(stale["rtx_ref_expired"], 0)
        self.assertEqual(old.sequence_number, current.sequence_number)
        await request(tx, seq + seq)
        self.assertEqual(len(data), 2)
        self.assertEqual(pc.video_pacer.snapshot()["nack_coalesced"], 1)
        pc.video_pacer.detach(pc)

    async def test_inflight_holds_exactly_until_completion(self):
        pc, tx, seq, data, now = create_peer("weak", 1)
        pacer = pc.video_pacer
        blocked, resume = asyncio.Event(), asyncio.Event()
        async def suspend(packet):
            blocked.set()
            await resume.wait()
            data.append(packet)
        pacer.send = suspend
        h = tx._RTCRtpSender__rtp_history
        refs = track(h)
        task = asyncio.create_task(request(tx, seq))
        await asyncio.wait_for(blocked.wait(), 2)
        h.clear()
        self.assertEqual(measure(refs)[0], 1)
        self.assertEqual(pacer.snapshot()["rtx_ref_slots"], 0)
        resume.set()
        await task
        self.assertEqual(measure(refs)[0], 0)
        self.assertEqual(pacer.snapshot()["rtx_ref_expired"], 1)
        pacer.detach(pc)

    async def test_error_cannot_mark_packet_or_affect_second_peer(self):
        a, ax, sa, da, _ = create_peer("weak", 1)
        b, bx, sb, db, _ = create_peer("weak", 1)
        p = a.video_pacer
        original = p.send
        async def fail(packet):
            raise ConnectionError("fake transport")
        p.send = fail
        with self.assertRaises(ConnectionError):
            await request(ax, sa)
        self.assertEqual(p.snapshot()["rtx_ref_slots"], 0)
        p.send = original
        await request(ax, sa)
        self.assertEqual(b.video_pacer.snapshot()["rtx_ref_slots"], 0)
        await request(bx, sb)
        # aiortc consumes the RTX sequence before passing bytes to the transport.
        self.assertEqual((len(da), len(db)), (1, 1))
        retry, fresh = RtpPacket.parse(da[0]), RtpPacket.parse(db[0])
        self.assertEqual(retry.payload, fresh.payload)
        self.assertEqual(retry.sequence_number, (fresh.sequence_number + 1) % 65536)
        p.detach(a)
        self.assertIsNone(p.repair_refs)
        self.assertFalse(any(k.startswith("rtx_ref_") for k in p.snapshot()))
        b.video_pacer.detach(b)

    async def test_unsupported_packet_type_falls_back_to_identity_never_id(self):
        pc, tx, seq, data, now = create_peer("", 1)
        pc.video_pacer.detach(pc)
        async def emit(n):
            data.append(n)
        tx._retransmit = emit
        h = tx._RTCRtpSender__rtp_history
        slot = seq[0] % rtc.RTP_HISTORY_SIZE
        h[slot] = SimpleNamespace(sequence_number=seq[0], payload=b"123")
        with self.assertRaises(TypeError):
            weakref.ref(h[slot])
        VideoPacer.install(pc, tx, coalesce=True, fine=True, smooth=True,
                           slice_tcp=True, repair_refs="weak")
        pc.video_pacer.clock = lambda: now[0]
        await request(tx, seq + seq)
        self.assertEqual(data, seq)
        self.assertEqual(pc.video_pacer.snapshot()["rtx_ref_fallback"], 1)
        h[slot] = SimpleNamespace(sequence_number=seq[0], payload=b"123")
        await request(tx, seq)
        self.assertEqual(data, seq + seq)
        pc.video_pacer.detach(pc)
