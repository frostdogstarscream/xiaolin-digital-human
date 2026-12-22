"""Run in a separate process in a Xiaolin candidate with a read-only voice key.
Only synthetic audio is sent. This test never changes live settings or enables a model.
"""
import asyncio
import audioop
import base64
import json
import sys
import time

sys.path.insert(0, "/formal/avatar-2d/experiments/qwen-realtime-v2")


async def check():
    from seeduplex import SeedConnection
    conn = SeedConnection(instructions="你是合成语音测试助手。请简短回答问题。", tools=[])
    try:
        await conn.connect()
        await conn._send("speech_text_buffer.commit", text="一加一等于几？只回答数字。")
        pcm = bytearray()
        while True:
            event = await conn.receive()
            if event["type"] == "response.audio.delta":
                pcm.extend(base64.b64decode(event["delta"], validate=True))
            if event["type"] == "response.done":
                break
        if not pcm or audioop.rms(pcm, 2) <= 160:
            raise RuntimeError("Missing test voice")
        data = audioop.ratecv(bytes(pcm), 2, 1, 24000, 16000, None)[0]
        await conn.send("input_audio_buffer.append", audio=base64.b64encode(data).decode())
        stop = first = None
        voiced = 0
        while True:
            event = await conn.receive()
            if event["type"] == "input_audio_buffer.speech_stopped":
                stop = time.monotonic()
            if event["type"] == "response.audio.delta":
                if first is None:
                    first = time.monotonic()
                voiced += int(audioop.rms(base64.b64decode(event["delta"], validate=True), 2) > 160)
            if event["type"] == "response.done":
                break
        if stop is None or not voiced:
            raise RuntimeError("Missing response or end of speech")
        return dict(status="passed", voiced=voiced, stop_to_pcm_ms=round((first-stop)*1000))
    finally:
        await conn.close()


if __name__ == "__main__":
    try:
        print(json.dumps(asyncio.run(asyncio.wait_for(check(), 45))))
    except Exception as exc:
        print(json.dumps(dict(status="failed", category=type(exc).__name__)))
        sys.exit(1)
