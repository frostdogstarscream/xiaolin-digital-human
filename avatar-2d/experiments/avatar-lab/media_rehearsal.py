"""Joint local verification with a fixed existing speech sample. No speaker output."""
import argparse
import asyncio
import audioop
import base64
from hashlib import sha256
import json
from pathlib import Path
import tempfile

import numpy as np

from rehearsal import QUESTION, Studio, Visitor, check
from local_media import LITE, Owner, PoseWorker, local_registry
from realtime_models import SeedConnection, channel_for
from voice_only import AudioConversation


class Replay:
    """Feed normalized, in-process events. Network I/O is intentionally absent."""
    def __init__(self):
        self.duplex, self.kiosk_replies = isinstance(self, SeedConnection), None
        self.sent, self.closes = [], 0

    async def send(self, kind, **kw):
        self.sent.append((kind, kw.get("owner")))

    async def receive(self):
        return self.incoming

    async def close(self):
        self.closes += 1

    async def push(self, conversation, kind, **data):
        self.incoming = dict(type=kind, **data)
        return await conversation.receive()


class DuplexReplay(Replay, SeedConnection):
    pass


async def feed(conversation, turn, raw, *, end):
    port = conversation.provider
    check(await port.push(conversation, "response.created", response={"id": turn}), "new turn")
    for offset in range(0, len(raw), 4190):
        piece = raw[offset:offset+4190]
        check(await port.push(conversation, "response.audio.delta", response_id=turn,
                              item_id=turn, delta=base64.b64encode(piece).decode()), "audio")
    if end:
        check(await port.push(conversation, "response.audio.done", response_id=turn), "eof")


async def perform(host, row, registry, pcm):
    role, spec = row["role"], row["spec"]
    guest = Visitor("luna", True, frozenset({"guide"}))
    dialogue = host.connect(role, guest, row["current"])
    owner = Owner(role, dialogue.session, row["current"])
    media, connections = None, []

    async def factory():
        port = {"seed-replay": DuplexReplay, "flash-replay": Replay}[spec["model"]]()
        connections.append(port)
        return port

    async def offline_recognize(raw):
        return {"text": spec["wake"]}

    voice = AudioConversation(role, spec["wake"], factory, offline_recognize)
    try:
        media = await registry.open(LITE.backend, owner, LITE.delivery,
                                    fps=LITE.fps, actions=True, interrupt=True)
        await voice.listen(1)
        await voice.detect_wake(pcm[:1920], voice.wake_epoch)
        check(voice.awake and voice.provider and len(connections) == 1, "wake failed")
        port = voice.provider
        check(channel_for(port).duplex == (spec["model"] == "seed-replay"), "wrong model path")
        interrupted = await host.ask(dialogue, "导览从哪里开始")
        sample = audioop.ratecv(pcm, 2, 1, 16000, 24000, None)[0]
        expected = audioop.ratecv(sample, 2, 1, 24000, 16000, None)[0]
        await feed(voice, interrupted.turn, sample[:9600], end=False)
        old = voice.generation, media.generation
        packet = voice.take(old[0])
        check(packet and packet.start, "no start")
        check(media.enqueue(np.frombuffer(packet.pcm, "<i2")/32768, {"id": interrupted.turn},
                            start=True, end=False, generation=old[1]), "first packet")
        check(await port.push(voice, "input_audio_buffer.speech_started"), "barge-in")
        dialogue.interrupt()
        media.cancel()
        await asyncio.gather(*tuple(voice.background))
        owner_id = interrupted.turn if port.duplex else None
        check(port.sent.count(("response.cancel", owner_id)) == 1, "upstream cancel owner")
        check(not await port.push(voice, "response.audio.done", response_id=interrupted.turn),
              "late provider callback")
        check(voice.take(old[0]) is None and media.take(owner, old[1]) is None, "old media")
        check(await host.acknowledge(dialogue, interrupted.turn) == "skipped", "interrupted memory")
        check(await port.push(voice, "input_audio_buffer.speech_stopped"), "speech end")
        reply = await host.ask(dialogue, QUESTION)
        check(reply.text == spec["articles"][0][1], "knowledge mismatch")
        check(media.request_motion("nod"), "motion unavailable")
        await feed(voice, reply.turn, sample, end=True)
        incoming = []
        while block := voice.take(voice.generation):
            check(block.response == reply.turn, "wrong turn")
            check(media.enqueue(np.frombuffer(block.pcm, "<i2")/32768, {"id": block.response},
                                start=block.start, end=block.end,
                                generation=media.generation), "application queue refused")
            incoming.append(block)
        check(b"".join(x.pcm for x in incoming) == expected and sum(x.end for x in incoming) == 1
              and sum(x.start for x in incoming) == 1, "sample mismatch")
        perf = await media.prepare()
        seq = []
        while frame := media.take(owner, media.generation):
            check(frame.reply == reply.turn and frame.owner == owner and frame.action == "nod",
                  "foreign frame")
            seq.append(frame.sample)
        check(media.idle() and seq == [LITE.sample_at(i) for i in range(perf["frames"])]
              and seq[-1] < len(expected)//2 <= LITE.sample_at(len(seq)), "pose alignment")
        check(await host.acknowledge(dialogue, reply.turn) == "saved", "missing completion")
        old_link = voice.connection_token
        check(await voice.tick(voice.wake_activity + 41), "idle timeout")
        check(not voice.awake and port.closes == 1, "retire")
        await voice.detect_wake(pcm[:1920], voice.wake_epoch)
        check(voice.awake and len(connections) == 2 and not await voice.accept(old_link, None),
              "wake after sleep")
        result = dict(role=role, model=spec["model"], route=reply.speaker, version=row["current"],
                      playback_blocks=len(incoming), end_blocks=1, dropped_old=True,
                      prior_cancelled=True, sample_equal=True, second_wake=True, **perf)
    finally:
        host.disconnect(dialogue)
        try:
            await voice.close()
        finally:
            if media is not None:
                check(await media.stop() and media.release(), "renderer release")
    check(all(p.closes == 1 for p in connections) and not voice.background, "voice cleanup")
    result["connections_closed"] = len(connections)
    return result


async def integration(directory, worker, pcm):
    if Path(directory).exists() and any(Path(directory).iterdir()):
        raise ValueError("Use a new scratch directory for this rehearsal")
    host = Studio(directory)
    try:
        await host.boot()
        registry = local_registry(worker)
        outcomes = await asyncio.gather(
            *(perform(host, row, registry, pcm) for row in host.views()), return_exceptions=True)
        for value in outcomes:
            if isinstance(value, BaseException):
                raise value
        check(all(not row["sessions"] for row in host.views()), "session leak")
        return dict(scope="offline", source_sha256=sha256(pcm).hexdigest(),
                    source_samples=len(pcm)//2, roles=outcomes, remaining=0)
    finally:
        await host.close()


async def main(args):
    with tempfile.TemporaryDirectory() as tmp:
        worker = await PoseWorker.start(args.root)
        try:
            result = await integration(tmp, worker, args.pcm.read_bytes())
        finally:
            await worker.close()
        result.update(worker_returncode=worker.process.returncode, requests=worker.sent)
        check(result["worker_returncode"] == 0, "worker exit")
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("root", type=Path)
    cli.add_argument("pcm", type=Path)
    asyncio.run(main(cli.parse_args()))
