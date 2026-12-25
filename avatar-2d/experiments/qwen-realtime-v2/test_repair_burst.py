"""Repeatable tests for RTX scheduling. No sockets, credentials or external audio."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import AsyncMock

from aiortc import rtcrtpsender as rtc
from aiortc.rtp import RtpPacket, RtcpRtpfbPacket, HeaderExtensionsMap, RTCP_RTPFB_NACK

from rtc_transport import TransportPolicy, RepairBurst, VideoPacer


def receiver(mode="yield", frames=32, first=65528, *, real_time=False):
    """Exercise aiortc's feedback loop, history lookup, RTX wrapping and serialization."""
    sent = []
    async def emit(packet):
        sent.append(packet)
    history = {}
    seq = [(first+i) % 65536 for i in range(frames)]
    assert len(seq)<=rtc.RTP_HISTORY_SIZE
    for s in seq:
        history[s%rtc.RTP_HISTORY_SIZE] = RtpPacket(
            payload_type=101, sequence_number=s, timestamp=120, ssrc=44,
            payload=s.to_bytes(2,"big")+b"x"*1198)
    tx = Obj(transport=Obj(_send_rtp=emit), _ssrc=44, _rtx_ssrc=45,
             _next_encoded_frame=AsyncMock(), _RTCRtpSender__rtp_history=history,
             _RTCRtpSender__rtx_payload_type=102, _RTCRtpSender__rtx_sequence_number=65532,
             _RTCRtpSender__log_debug=lambda *args:None,
             _RTCRtpSender__rtp_header_extensions_map=HeaderExtensionsMap())
    tx._retransmit = rtc.RTCRtpSender._retransmit.__get__(tx)
    pc = Obj()
    VideoPacer.install(pc,tx,coalesce=True,fine=True,smooth=True,slice_tcp=True,repair_burst=mode)
    p=pc.video_pacer
    if not real_time:
        p.clock=lambda:1.
    p.observe_path({"route_id":3})
    return pc,tx,seq,sent


async def request(tx,seq):
    nack = RtcpRtpfbPacket(fmt=RTCP_RTPFB_NACK,ssrc=91,media_ssrc=44,lost=seq)
    await rtc.RTCRtpSender._handle_rtcp_packet(tx,nack)


class RepairSchedulingTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_nack_bytes_order_wrap_and_audio_progress(self):
        recordings=[]
        for mode,expected in [("",32),("observe",32),("yield",8)]:
            pc,tx,seq,sent=receiver(mode)
            due=[]
            asyncio.get_running_loop().call_soon(lambda:due.append(len(sent)))
            await request(tx,seq)
            await asyncio.sleep(0)
            self.assertEqual(due,[expected])
            self.assertEqual(len(sent),len(seq))
            self.assertEqual([int.from_bytes(p[12:14],"big")for p in sent],seq)
            recordings.append(sent)
            state=pc.video_pacer.snapshot()
            self.assertEqual(state["history_misses"],0)
            if mode:
                self.assertEqual(state["rtx_burst_calls"],32)
                self.assertEqual(state["rtx_burst_groups"],4)
                self.assertEqual(state["rtx_burst_yields"],4 if mode=="yield" else 0)
            else:
                self.assertFalse(any(k.startswith("rtx_burst") for k in state))
        self.assertEqual(recordings[0],recordings[1])
        self.assertEqual(recordings[1],recordings[2])

    async def test_loss_of_tcp_evidence_disarms_partial_batches(self):
        pc,tx,seq,sent=receiver()
        p=pc.video_pacer
        p.sleep=AsyncMock()
        await request(tx,seq[:7])
        for route in (1,2,None):
            p.observe_path(dict(route_id=route))
        p.observe_path(dict(route_id=3))
        await request(tx,seq[7:8])
        p.clock=lambda:2.9
        await request(tx,seq[8:24])
        self.assertEqual(p.snapshot()["rtx_burst_tcp"],8)
        p.sleep.assert_not_awaited()
        self.assertEqual(len(sent),24)
        p.observe_path(dict(route_id=3))
        await request(tx,seq[24:])
        p.sleep.assert_awaited_once_with(0)

    async def test_history_misses_and_coalesced_repeats_never_earn_checkpoints(self):
        pc,tx,seq,sent=receiver()
        p=pc.video_pacer
        await request(tx,[500]*10+seq[:7]+seq[:7])
        first=p.snapshot()
        self.assertEqual(first["history_misses"],10)
        self.assertEqual(first["nack_coalesced"],7)
        self.assertEqual(first["rtx_burst_calls"],7)
        self.assertEqual(first["rtx_burst_groups"],0)
        await request(tx,seq[7:8])
        second=p.snapshot()
        self.assertEqual(second["rtx_burst_calls"],1)
        self.assertEqual(second["rtx_burst_groups"],1)
        self.assertEqual(len(sent),8)

    async def test_cancellation_after_send_and_detachment(self):
        pc,tx,seq,sent=receiver()
        p=pc.video_pacer
        p.sleep=AsyncMock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):
            await request(tx,seq)
        self.assertEqual(len(sent),8)
        p.detach(pc)
        self.assertIsNone(p.repair_burst)
        self.assertFalse(hasattr(pc,"video_pacer"))
        await request(tx,seq[8:])
        self.assertEqual(len(sent),len(seq))
        p.sleep.assert_awaited_once()

    async def test_failed_send_does_not_advance_and_can_retry(self):
        pc,tx,seq,sent=receiver()
        p=pc.video_pacer
        saved=p.send
        p.send=AsyncMock(side_effect=ConnectionError)
        with self.assertRaises(ConnectionError):
            await request(tx,seq[:1])
        self.assertEqual(p.snapshot()["rtx_burst_calls"],0)
        p.send=saved
        await request(tx,seq[:1])
        self.assertEqual(len(sent),1)

    def test_idle_break_and_timer_reversal(self):
        burst=RepairBurst("yield")
        for t in (1.,1.02,.25):
            for _ in range(7):
                self.assertFalse(burst.complete(t,5))
        self.assertTrue(burst.complete(.25,5))
        self.assertEqual(burst.snapshot()["rtx_burst_groups"],1)
        with self.assertRaises(ValueError):
            RepairBurst("other")

    def test_scoped_to_one_validation_profile(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            env={"AVATAR_RTC_TRIAL":"b3","AVATAR_RTC_SLICE":"1","AVATAR_RTC_REPAIR_BURST":"yield"}
            def cfg(studio=True, **changes):
                return TransportPolicy.resolve(studio=studio,root=root,bundle_host=None,env=dict(env,**changes))
            self.assertNotIn("repair_burst",cfg().summary())
            (root/".validating").touch()
            self.assertEqual(cfg().summary()["repair_burst"],"yield")
            self.assertEqual(cfg(AVATAR_RTC_REPAIR_BURST="observe").repair_burst,"observe")
            self.assertFalse(cfg(studio=False).repair_burst)
            for k,v in (("SLICE","0"),("REPAIR_BURST","yes"),("TX_TRACE","1"),("YIELD","1"),
                        ("MEDIA_CLOCK","1"),("SMALL","1"),("RATE_METER","1"),("REPAIR_METER","1"),
                        ("BUFFER","fixed"),("RELAY_RECOVERY","1"),("MAIN","6800"),("PLAYOUT_METER","1")):
                with self.assertRaises(ValueError):
                    cfg(**{"AVATAR_RTC_"+k:v})
            (root/"activated.json").touch()
            self.assertFalse(cfg().repair_burst)


async def replay_batches(groups=12, sizes=(8,32,128)):
    """Compare a callback already due when the NACK handler begins.

    There is no simulated audio payload or network. The sink captures the
    serialized, unencrypted RTX packets solely to verify byte equivalence.
    """
    import time
    records=[]
    for n in sizes:
        reference=None
        for group in range(groups+1):
            for mode in ("observe","yield","yield","observe"):
                pc,tx,seq,sent=receiver(mode,n,real_time=True)
                progress=[]
                loop=asyncio.get_running_loop()
                loop.call_soon(lambda:progress.append((len(sent),time.perf_counter_ns())))
                start=time.perf_counter_ns()
                await request(tx,seq)
                done=time.perf_counter_ns()
                await asyncio.sleep(0)
                if len(progress)!=1 or len(sent)!=n or (reference is not None and reference!=sent):
                    raise ValueError("Inconsistent RTX replay")
                reference=sent
                result=pc.video_pacer.snapshot()
                pc.video_pacer.detach(pc)
                if group:
                    records.append(dict(group=group,size=n,mode=mode,packets_at_callback=progress[0][0],
                                        due_us=round((progress[0][1]-start)/1000),full_us=round((done-start)/1000),
                                        groups=result["rtx_burst_groups"],yields=result["rtx_burst_yields"]))
    return records


if __name__=="__main__":
    unittest.main()
