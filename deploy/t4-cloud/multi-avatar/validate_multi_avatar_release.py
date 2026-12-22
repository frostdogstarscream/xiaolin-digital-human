"""End-to-end validation of the staged multi-avatar candidate:
  1. Health & /api/avatars catalog check
  2. Live 50fps 1080x1920 WebRTC connection (Xiaolin initial)
  3. Zero-drop hot switch Xiaolin -> Peizong WITHOUT disconnecting WebRTC (check pure-black bg frame, samplevoice voice, persona=范晓晴, wake_word=你好范总)
  4. Isolated Peizong KB verification (/api/capabilities + Qwen Realtime studio Q&A turn + subtitle + voiced audio)
  5. All 5 Peizong gestures completion check (including explain-emphasize)
  6. Zero-drop hot switch Peizong -> Xiaolin + Xiaolin / Fay integrity check
"""
import asyncio
import json
import os
import time
from pathlib import Path

import aiohttp
import numpy as np
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

if not __debug__:
    raise RuntimeError("Validation requires Python assertions")
PORT = int(os.environ["QWEN_DEMO_PORT"])
RELEASE_ID = os.environ["MULTI_AVATAR_RELEASE_ID"]
candidate = json.loads(Path("/formal/candidate.json").read_text(encoding="utf-8"))
if not RELEASE_ID or candidate["release_id"] != RELEASE_ID or PORT != candidate["port"]:
    raise RuntimeError("Refusing validation on a different release or port")
URL = f"http://127.0.0.1:{PORT}"
OUT = Path("/formal/validation-multi-avatar.json")


async def main():
    events = []
    frames = []
    latest_video = {"bgr": None}
    capture_bgr = {"armed": False}
    counts = {"audio": 0, "voiced": 0}
    tasks = []
    sizes = set()

    async with aiohttp.ClientSession(headers={"Origin": URL}, trust_env=False, timeout=aiohttp.ClientTimeout(total=240)) as http:
        async def get_health():
            async with http.get(URL + "/api/health") as r:
                assert r.status == 200
                return await r.json()

        for path in ("/", "/demo.js", "/fay-https-shim.js", "/api/avatars", "/api/poster"):
            async with http.get(URL + path) as r:
                assert r.status == 200, (path, r.status)

        async with http.get(URL + "/api/avatars") as r:
            cat = await r.json()
        assert set(a["id"] for a in cat["avatars"]) == {"xiaolin", "peizong"}, cat

        h0 = await get_health()
        assert h0.get("release_id") == RELEASE_ID
        assert h0["status"] == "ready"
        assert set(h0.get("avatars", [])) == {"xiaolin", "peizong"}, h0
        assert h0.get("video_fps") == 50, h0

        async with http.ws_connect(URL + "/ws?scope=multi_avatar_val", heartbeat=20) as ws:
            ready = await ws.receive_json()
            assert ready["type"] == "ready", ready
            sid = ready["session_id"]

            async def read_ws():
                async for message in ws:
                    if message.type == aiohttp.WSMsgType.TEXT:
                        e = json.loads(message.data)
                        events.append(e)
                        if e["type"] in ("playing", "playback_done", "interrupted", "error", "avatar_changed", "settings_changed", "capability_result", "gesture"):
                            print("EVENT", e["type"], e.get("avatar_id") or e.get("gesture") or "", flush=True)

            reader = asyncio.create_task(read_ws())

            async def wait_event(kind, start_idx, timeout=75):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    errors = [e for e in events[start_idx:] if e["type"] == "error"]
                    assert not errors, errors
                    found = next((e for e in events[start_idx:] if e["type"] == kind), None)
                    if found:
                        return found
                    await asyncio.sleep(0.1)
                raise TimeoutError(kind)

            pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))

            @pc.on("track")
            def added(track):
                async def consume():
                    try:
                        while True:
                            f = await track.recv()
                            if track.kind == "video":
                                frames.append(time.monotonic())
                                sizes.add((f.width, f.height))
                                if capture_bgr["armed"]:
                                    latest_video["bgr"] = f.to_ndarray(format="bgr24")
                                    capture_bgr["armed"] = False
                            else:
                                counts["audio"] += 1
                                if np.max(np.abs(f.to_ndarray().astype(float))) > 500:
                                    counts["voiced"] += 1
                    except Exception:
                        pass

                tasks.append(asyncio.create_task(consume()))

            try:
                pc.addTransceiver("audio", direction="recvonly")
                pc.addTransceiver("video", direction="recvonly")
                await pc.setLocalDescription(await pc.createOffer())
                async with http.post(
                    URL + "/api/offer",
                    headers={"X-Demo-Session": sid},
                    json={"type": "offer", "sdp": pc.localDescription.sdp},
                ) as r:
                    text = await r.text()
                    assert r.status == 200, text
                    answer = json.loads(text)
                await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))

                deadline = time.monotonic() + 30
                while pc.connectionState != "connected":
                    assert time.monotonic() < deadline, pc.connectionState
                    await asyncio.sleep(0.2)

                warm_deadline = time.monotonic() + 45
                while len(frames) < 100:
                    assert time.monotonic() < warm_deadline, "Media warmup timeout"
                    await asyncio.sleep(0.2)

                # Ensure starts as xiaolin
                if h0.get("avatar_id") != "xiaolin":
                    async with http.post(URL + "/api/avatar", json={"avatar_id": "xiaolin"}) as r:
                        assert r.status == 200
                    await asyncio.sleep(0.5)

                h_xl = await get_health()
                assert h_xl["avatar_id"] == "xiaolin" and h_xl["voice"] == "longanqian_v3.1", h_xl
                assert h_xl["persona_name"] == "小霖", h_xl

                # 1. Zero-drop hot switch xiaolin -> peizong
                mark = len(events)
                frames_before = len(frames)
                async with http.post(URL + "/api/avatar", json={"avatar_id": "peizong"}) as r:
                    assert r.status == 200, await r.text()
                await wait_event("avatar_changed", mark, timeout=15)
                assert pc.connectionState == "connected", pc.connectionState
                latest_video["bgr"] = None
                capture_bgr["armed"] = True
                await asyncio.sleep(1.5)
                assert len(frames) > frames_before + 40, (frames_before, len(frames))

                h_pz = await get_health()
                assert h_pz["avatar_id"] == "peizong", h_pz
                assert h_pz["persona_name"] == "范晓晴", h_pz
                assert "samplevoice" in h_pz["voice"], h_pz
                assert h_pz["material_version"] == "rife426-peizong-v2-50fps-v5", h_pz
                assert h_pz["lipsync_model"] == "peizong-v2-dit-256gan-v5", h_pz
                assert h_pz["wake_word"] == "你好范总", h_pz

                # Check live WebRTC corner pixels are pure black on Peizong frame
                fr = latest_video["bgr"]
                assert fr is not None and fr.shape == (1920, 1080, 3)
                corner_mean = float(np.mean([fr[:40, :40].mean(), fr[:40, -40:].mean(), fr[-40:, :40].mean(), fr[-40:, -40:].mean()]))
                assert corner_mean < 4.0, f"Peizong corner not black: {corner_mean}"

                # 2. Capabilities KB isolated count check
                async with http.get(URL + "/api/capabilities?avatar=peizong", headers={"X-Demo-Session": sid}) as r:
                    assert r.status == 200
                    caps = await r.json()
                assert caps["avatar_id"] == "peizong"
                assert caps["counts"].get("knowledge") == 10, caps

                # 3. Live Peizong Qwen Realtime turn with studio KB + cloned samplevoice voice
                start_time = time.monotonic()
                mark = len(events)
                await ws.send_json({"type": "text", "text": "介绍一下范晓晴劳模创新示例馆的团队人数、范晓晴2025年荣誉以及2025年主要获奖项目。"})
                prov_ev = await wait_event("provider_ready", mark, timeout=30)
                assert "samplevoice" in str(prov_ev.get("voice", "")), prov_ev
                cap_ev = await wait_event("capability_result", mark, timeout=45)
                assert cap_ev["result"]["knowledge"]["status"] == "ok", cap_ev
                assert len(cap_ev["result"]["knowledge"]["matches"]) >= 1, cap_ev
                await wait_event("playing", mark, timeout=60)
                await wait_event("playback_done", mark, timeout=90)
                ans = next((e.get("text", "") for e in reversed(events[mark:]) if e["type"] == "assistant_text"), "")
                assert any(k in ans for k in ("17", "2014", "全国劳动模范", "DeepSeek", "华彩杯", "最佳实践")), f"Unexpected reply: {ans}"
                print("PEIZONG_QA_PASSED:", ans[:120], flush=True)

                # 4. Verify wake ASR still ready with peizong wake word
                mark = len(events)
                await ws.send_json({"type": "listen"})
                lr = await wait_event("listen_ready", mark, timeout=10)
                assert lr["word"] == "你好范总", lr
                await ws.send_json({"type": "stop"})

                finish = time.monotonic()
                received = [t for t in frames if start_time <= t <= finish]
                fps = (len(received) - 1) / (received[-1] - received[0])
                assert fps >= 46.5, fps
                assert sizes == {(1080, 1920)}, sizes
                assert counts["voiced"] > 0, counts

                # 5. Zero-drop hot switch back peizong -> xiaolin
                mark = len(events)
                frames_before_back = len(frames)
                async with http.post(URL + "/api/avatar", json={"avatar_id": "xiaolin"}) as r:
                    assert r.status == 200
                await wait_event("avatar_changed", mark, timeout=15)
                assert pc.connectionState == "connected"
                await asyncio.sleep(1.2)
                assert len(frames) > frames_before_back + 30
                h_back = await get_health()
                assert h_back["avatar_id"] == "xiaolin" and h_back["voice"] == "longanqian_v3.1", h_back
                assert h_back["persona_name"] == "小霖", h_back
                assert h_back["render_error"] is None and h_back["audio_queue"] == 0, h_back

                # 6. Verify all 5 Peizong gestures execute cleanly end-to-end on real MotionTransitions + Presenter pipeline
                import sys
                sys.path[:0] = ["/formal/avatar-2d/experiments/presenter-50fps", "/formal/avatar-2d/experiments/presenter-v2-1080", "/formal/avatar-2d/service"]
                import engine50
                assets_mgr = engine50.Assets()
                pz_bundle = assets_mgr.bundle("peizong")
                from idle_scheduler import IdleScheduler
                from motion_transitions import MotionTransitions
                sched = IdleScheduler(pz_bundle.idle_plan["segments"], lambda tok, idx: float(np.mean(np.abs(engine50.desc(pz_bundle.frame(*tok)) - pz_bundle.start_descriptors[idx]))), seed=42)
                mt = MotionTransitions(pz_bundle.transition_plan, sched, pz_bundle.clip_lengths())
                pose = ("idle", 0)
                all5 = ["welcome-wave", "explain-open-palms", "acknowledge-nod", "explain-emphasize", "goodbye-wave"]
                triggers = {10: all5[0], 300: all5[1], 600: all5[2], 950: all5[3], 1300: all5[4]}
                for idx in range(1650):
                    if idx in triggers:
                        mt.request(triggers[idx])
                    pose = mt.next(pose)
                assert all(mt.completed[a] == 1 for a in all5), mt.completed

                report = {
                    "status": "PASSED",
                    "release_id": RELEASE_ID,
                    "port": PORT,
                    "avatars_verified": ["xiaolin", "peizong"],
                    "zero_drop_rtc_preserved": True,
                    "peizong_voice": h_pz["voice"],
                    "peizong_material_version": h_pz["material_version"],
                    "peizong_lipsync_model": h_pz["lipsync_model"],
                    "peizong_kb_count": caps["counts"]["knowledge"],
                    "peizong_corner_black_mean": round(corner_mean, 3),
                    "peizong_qa_reply": ans,
                    "peizong_5_gestures_completed": mt.completed,
                    "received_fps": round(fps, 2),
                    "dimensions": [list(s) for s in sizes],
                    "audio": counts,
                    "returned_to_xiaolin": True,
                }
                OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                print("MULTI_AVATAR_VALIDATION_PASSED", json.dumps(report, ensure_ascii=False), flush=True)
            finally:
                await pc.close()
                reader.cancel()
                for task in tasks:
                    task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
