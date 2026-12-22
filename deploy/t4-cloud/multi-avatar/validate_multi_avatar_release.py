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


async def synthetic_pcm(phrase="一加一等于几？只回答数字。"):
    import sys, base64, audioop
    sys.path.insert(0, "/formal/avatar-2d/experiments/qwen-realtime-v2")
    from provider import QwenConnection, voice_for
    conn=QwenConnection(voice=voice_for("xiaolin"),instructions="只朗读指定的一句问句，不要解答。",tools=[])
    try:
        await conn.connect()
        await conn.send("conversation.item.create",item=dict(type="message",role="user",
            content=[dict(type="input_text",text="请朗读这句话："+phrase)]))
        await conn.send("response.create")
        pcm=bytearray()
        while True:
            e=await asyncio.wait_for(conn.receive(),15)
            if e["type"]=="response.audio.delta":
                pcm.extend(base64.b64decode(e["delta"]))
            if e["type"]=="response.done":
                break
        data=audioop.ratecv(bytes(pcm),2,1,24000,16000,None)[0]
        tail=max(i+640 for i in range(0,len(data),640) if audioop.rms(data[i:i+640],2)>328)
        return data,tail/32000
    finally:
        await conn.close()


async def main(comparison=None, normal=False):
    kiosk = candidate.get("kiosk", False)
    events = []
    frames = []
    latest_video = {"bgr": None}
    capture_bgr = {"armed": False}
    counts = {"audio": 0, "voiced": 0}
    voiced_at = []
    media = {"audio": [], "video": []}
    single = candidate.get("xiaolin_only", False)
    expected = {"xiaolin"} if single else {"xiaolin", "peizong"}
    tasks = []
    sizes = set()

    async with aiohttp.ClientSession(headers={"Origin": URL}, trust_env=False, timeout=aiohttp.ClientTimeout(total=780 if comparison else 240)) as http:
        async def get_health():
            async with http.get(URL + "/api/health") as r:
                assert r.status == 200
                return await r.json()

        for path in ("/", "/demo.js", "/fay-https-shim.js", "/api/avatars", "/api/poster"):
            if kiosk and path == "/fay-https-shim.js":
                continue
            async with http.get(URL + path) as r:
                assert r.status == 200, (path, r.status)

        async with http.get(URL + "/api/avatars") as r:
            cat = await r.json()
        assert set(a["id"] for a in cat["avatars"]) == expected, "Unexpected avatar catalog"

        h0 = await get_health()
        assert h0.get("release_id") == RELEASE_ID
        assert h0["status"] == "ready"
        assert set(h0.get("avatars", [])) == expected, "Unexpected assets"
        assert h0.get("video_fps") == 50, h0

        if kiosk:
            assert h0["kiosk"] and h0["knowledge_backend"]=="m3.1"
            for path in ("/api/settings", "/api/logs", "/api/logs/export", "/api/capabilities",
                         "/api/fay/status", "/ws?takeover=1", "/ws?scope=staff"):
                async with http.get(URL + path) as r:
                    assert r.status == 403, path
            admin = {"X-Xiaolin-Admin":Path("/run/secrets/xiaolin-admin.key").read_text().strip()}
            async with http.get(URL + "/api/settings", headers=admin) as r:
                assert r.status == 200
                cfg = await r.json()
                assert not cfg["memory_enabled"] and not cfg["mcp_enabled"] and cfg["knowledge_enabled"]
            for patch in ({"memory_enabled":True},{"dialogue_mode":"fay_agent"}):
                async with http.post(URL + "/api/settings", headers=admin, json=patch) as r:
                    assert r.status == 400
            async with http.get(URL + "/api/capabilities?avatar=peizong", headers=admin) as r:
                assert r.status == 400
            async with http.get(URL + "/api/capabilities", headers=admin) as r:
                assert r.status == 200
                library = await r.json()
                assert library["backend"] == "m3.1"
            async with http.post(URL + "/api/admin/search", headers=admin, json={"query":"小霖内部业务验收编号是什么"}) as r:
                assert r.status == 200
                answer = await r.json()
                if library["count"] == 0:
                    assert not answer["matches"]
        scope = "default" if normal else "xiaolin_validation" if single else "multi_avatar_val"
        async with http.ws_connect(URL + "/ws?scope="+scope, heartbeat=20) as ws:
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
                            if comparison is not None:
                                media[track.kind].append((time.monotonic(), float(f.pts*f.time_base)))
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
                                    voiced_at.append(time.monotonic())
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

                if single:
                    assert h_xl.get("video_codec")=="H264",h_xl.get("video_codec")
                    if normal:
                        assert not ready["validation"] and ready["kiosk"] and ready["model"] == "qwen-audio-3.1-realtime-flash"
                        async with http.get(URL + "/ws") as r:
                            assert r.status == 409
                        mark = len(events)
                        await ws.send_json({"type":"listen"})
                        await wait_event("listen_ready", mark, 12)
                        wake = ready["settings"]["wake_word"].split("，")[0].split(",")[0]
                        pcm, _ = await synthetic_pcm(wake+"，一加一等于几？")
                        data = pcm + bytes(32000*2)
                        begin = time.monotonic()
                        for i in range(0,len(data),1280):
                            await asyncio.sleep(max(0,begin+(i+1280)/32000-time.monotonic()))
                            await ws.send_bytes(data[i:i+1280].ljust(1280,b"\0"))
                            if any(e["type"]=="wake_detected" for e in events[mark:]):
                                break
                        await wait_event("wake_detected", mark, 25)
                        await wait_event("playback_done", mark, 40)
                        for kind in ("sleep", "stop"):
                            mark = len(events)
                            await ws.send_json({"type":kind})
                            state = await wait_event("wake_state", mark, 15)
                            assert state["state"] == ("waiting" if kind=="sleep" else "off")
                        mark = len(events)
                        await ws.send_json({"type":"text","text":"请从一数到十。"})
                        await wait_event("playing",mark,35)
                        mark = len(events)
                        await ws.send_json({"type":"interrupt"})
                        await wait_event("interrupted",mark,10)
                        for prompt in ("请简单介绍一下你自己。","小霖内部业务验收编号是什么？不知道请说无法核实。"):
                            mark, before = len(events), counts["voiced"]
                            await ws.send_json({"type":"text","text":prompt})
                            await wait_event("playing",mark,35)
                            await wait_event("playback_done",mark,50)
                            assert counts["voiced"] > before and not any(e["type"]=="error" for e in events)
                        assert sizes == {(1080,1920)}
                        result = dict(release_id=RELEASE_ID,kiosk=True,model=ready["model"],turns=2,
                                      m31=True,documents=library["count"],access=True,wake=True,interrupt=True,
                                      voiced=counts["voiced"],frames=len(frames))
                        Path("/formal/normal-validation.json").write_text(json.dumps(result))
                        return
                    assert ready.get("validation") and ready.get("mic_packet_ms")==40
                    assert [a["id"] for a in ready["avatars"]]==["xiaolin"]
                    assert ready["settings"]["vad_silence_ms"]==candidate["vad_ms"]
                    for path in ("/api/avatar", "/api/settings"):
                        async with http.post(URL+path,json={"avatar_id":"peizong"}) as r:
                            assert r.status == (403 if kiosk else 400), "Offline avatar not rejected"
                    async with http.get(URL+"/api/capabilities?avatar=peizong",headers={"X-Demo-Session":sid}) as r:
                        assert r.status == (403 if kiosk else 400)
                    async with http.get(URL+"/api/poster?avatar=peizong") as r:
                        assert r.status == 404
                    if comparison is not None:
                        assert ready.get("seeduplex_available") and not Path("/formal/activated.json").exists()
                        return await comparison(URL, http, sid, ws, events, wait_event, get_health,
                                                pc, frames, voiced_at, media)
                    pcm, tail = await synthetic_pcm()
                    mark = len(events)
                    await ws.send_json({"type":"text","text":"请只说一个字，好。"})
                    await wait_event("playback_done",mark,35)
                    samples=[]
                    started=time.monotonic()
                    for _ in range(6):
                        await asyncio.sleep(1)
                        mark=len(events)
                        initial=len(voiced_at)
                        begin=time.monotonic()
                        data=pcm+bytes(32000*2)
                        for i in range(0,len(data),1280):
                            await asyncio.sleep(max(0,begin+(i+1280)/32000-time.monotonic()))
                            await ws.send_bytes(data[i:i+1280].ljust(1280,b"\0"))
                            if any(e["type"]=="speech_stopped" for e in events[mark:]):
                                break
                        await wait_event("speech_stopped",mark,10)
                        playing=await wait_event("playing",mark,25)
                        await wait_event("playback_done",mark,30)
                        await asyncio.sleep(.25)
                        timing=playing["timing"]
                        assert timing["validation"] and timing["source"]=="voice" and not timing["tool_used"]
                        assert len(voiced_at)>initial and timing["vad_ms"]==candidate["vad_ms"]
                        row=dict(voice_to_rtc_ms=round((voiced_at[initial]-begin-tail)*1000),
                                 pcm_to_play_ms=round(playing["pcm_to_play_ms"]),**timing)
                        assert row["voice_to_rtc_ms"]>0 and "stop_to_pcm_ms" in row
                        samples.append(row)
                        print("VOICE",row["voice_to_rtc_ms"],row["stop_to_pcm_ms"],row["pcm_to_play_ms"],flush=True)
                    endmark=len(events)
                    await ws.send_json({"type":"stop"})
                    await wait_event("provider_stopped",endmark,10)
                    received=[t for t in frames if t>=started]
                    fps=(len(received)-1)/(received[-1]-received[0])
                    h=await get_health()
                    print("MEDIA",round(fps,2),sizes,counts,len(received),file=__import__("sys").stderr,flush=True)
                    stats=h["render_stats"]
                    assert stats["alignment_checks"]>0 and stats["alignment_errors"]==0, "PCM/token mismatch"
                    print("SYNC",stats["alignment_checks"],stats["alignment_errors"],stats["speech_gaps"],stats["lookahead_frames"],flush=True)
                    assert fps>=46.5 and sizes=={(1080,1920)} and counts["voiced"]>0
                    assert pc.connectionState=="connected" and not h["render_error"] and h["avatar_id"]=="xiaolin"
                    report=dict(status="PASSED",release_id=RELEASE_ID,port=PORT,avatars_verified=["xiaolin"],
                                peizong_blocked=True,returned_to_xiaolin=True,received_fps=round(fps,2),
                                video_codec=h["video_codec"],dimensions=[list(s) for s in sizes],audio=counts,samples=samples,vad_ms=candidate["vad_ms"])
                    OUT.write_text(json.dumps(report,indent=2),encoding="utf-8")
                    print("XIAOLIN_VALIDATED",round(fps,2),len(samples),flush=True)
                    return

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


async def switch_models(url, http, sid, ws, events, wait_event, health, pc, frames, voiced, media):
    """Exercise the real admin route on an isolated candidate before sealing its settings."""
    assert candidate.get("kiosk") and Path("/formal/.validating").is_file()
    assert not Path("/formal/activated.json").exists()
    headers = {"X-Xiaolin-Admin":Path("/run/secrets/xiaolin-admin.key").read_text().strip()}
    original = (await health())["model"]
    assert original == "qwen-audio-3.1-realtime-flash"
    pcm, _ = await synthetic_pcm()
    async def select(model):
        async with http.patch(url+"/api/settings",headers=headers,json={"model":model}) as r:
            assert r.status==200 and (await r.json())["model"]==model
        h=await health()
        assert h["rtc_connected"] and not h["provider_connected"] and not h["audio_queue"]
    try:
        for model in ("doubao-seeduplex-3.0",original):
            await select(model)
            mark, before = len(events), len(voiced)
            await ws.send_json({"type":"validation_connect"})
            assert (await wait_event("provider_ready",mark,20))["model"] == model
            data = pcm + bytes(32000*3)
            begin=time.monotonic()
            for i in range(0,len(data),1280):
                await asyncio.sleep(max(0,begin+(i+1280)/32000-time.monotonic()))
                await ws.send_bytes(data[i:i+1280].ljust(1280,b"\0"))
                if any(e["type"]=="speech_stopped" for e in events[mark:]):
                    break
            await wait_event("speech_stopped",mark,10)
            played=await wait_event("playing",mark,30)
            await wait_event("playback_done",mark,35)
            assert played["timing"]["model"] == model and len(voiced)>before
            assert pc.connectionState=="connected"
            mark=len(events)
            await ws.send_json({"type":"stop"})
            await wait_event("provider_stopped",mark,10)
            await asyncio.sleep(.6)
    finally:
        if (await health())["model"]!=original:
            await select(original)
    Path("/formal/switch-validation.json").write_text(json.dumps(dict(
        release_id=RELEASE_ID,passed=True,returned=original)))


if __name__ == "__main__":
    import sys
    if sys.argv[1:]==["--switch"]:
        asyncio.run(main(comparison=switch_models))
        sys.exit(0)
    asyncio.run(main())
    if candidate.get("kiosk"):
        time.sleep(2)
        asyncio.run(main(normal=True))
