"""50 fps render loop for Multi-Avatar DiT-v2 (256x256 Dual-Reference GAN Student):
- Pre-articulation smoothstep over the buffered future frames
- Solid alpha=1.0 across active speech + 22-frame (440ms) post-speech geometric lip-closure tail
- 8-frame closed-mouth smoothstep ramp back to 0.0 (zero GPU overhead during pure idle!)
- Atomic render-thread AvatarBundle hot-swap with zero WebRTC stream interruption
"""
import os
import numpy as np
import time
from engine_baseline import clear_queue, AudioFrameData

LEFT_HIST_CHUNKS = 30  # 600ms rolling past context for Whisper encoder (adds 0ms latency)


def _compute_batch_envelopes(presenter, packets) -> list[float]:
    with presenter.asr.output_queue.mutex:
        future_packets = list(presenter.asr.output_queue.queue)

    alphas = []
    for i in range(len(packets)):
        cur_speaking = packets[i].type == 0
        if cur_speaking:
            presenter._post_speech_hold = 30
            alphas.append(1.0)
            continue

        hold = presenter._post_speech_hold
        if hold > 8:
            post_a = 1.0
        elif hold > 0:
            t = hold / 9.0
            post_a = t * t * (3.0 - 2.0 * t)
        else:
            post_a = 0.0
        if hold > 0:
            presenter._post_speech_hold = hold - 1

        upcoming = packets[i + 1 :] + future_packets
        first_speech_dist = None
        for idx_u, pkt_u in enumerate(upcoming[:10]):
            if pkt_u.type == 0:
                first_speech_dist = idx_u + 1
                break
        if first_speech_dist is not None and presenter.opt.r == 5:
            t = min(1.0, max(0.0, (6 - first_speech_dist) / 4.0))
            pre_a = t * t * (3.0 - 2.0 * t)
        elif first_speech_dist is not None and first_speech_dist <= 4:
            pre_a = 1.0
        elif first_speech_dist is not None and first_speech_dist <= 10:
            t = (11.0 - first_speech_dist) / 7.0
            pre_a = t * t * (3.0 - 2.0 * t)
        else:
            pre_a = 0.0

        alphas.append(max(post_a, pre_a))
    return alphas


def _prime_render_thread(self):
    # CUDA first-use work also happens on the media thread. Prime it before
    # starting either RTP clock. Never enqueue dummy media or advance a pose.
    start = time.monotonic()
    pcm = np.zeros((LEFT_HIST_CHUNKS + self.batch_size + 10) * self.chunk, np.float32)
    tokens = [self.pose] * self.batch_size
    pred = self._infer(tokens, pcm)
    self._compose(tokens[0], pred[0])
    self._ema_pred = None
    if getattr(self, "_lip_filter", None) is not None:
        self._lip_filter.reset()
    self._speech_recent = 0
    self.stats['render_warmup_ms'] = round((time.monotonic()-start)*1000, 1)


def _wait_for_media(self, quit_event):
    # During negotiation, only the static warmup may run. Wait for an RTP
    # sender to call recv() before advancing either clock, pose or PCM queue.
    demand = getattr(self, 'media_demand', None)
    if demand is not None:
        start = time.monotonic()
        while not quit_event.is_set() and not demand.wait(.05):
            pass
        self.stats['render_demand_wait_ms'] = round((time.monotonic() - start) * 1000, 1)


def render(self, quit_event):
    self.quit_event = quit_event
    try:
        peizong = os.getenv('PEIZONG_PREVIEW') == '1' and self.opt.avatar_id == 'peizong'
        if (self.opt.r == 5 or peizong) and not quit_event.is_set():
            _prime_render_thread(self)
            _wait_for_media(self, quit_event)
        while not quit_event.is_set():
            # A small idle queue reduces start latency. Keep the full budget
            # while running inference or closing a mouth after speech.
            idle = (self.opt.r == 5 or peizong) and not self._post_speech_hold and not self._active_audio
            if self.output.get_buffer_size() >= (3 if idle else 4):
                quit_event.wait(0.005)
                continue
            with self.lock:
                generation = self.generation
                if self.reset_requested.is_set():
                    self.reset_requested.clear()
                    if getattr(self, "_pending_bundle", None) is not None:
                        self._apply_bundle_locked(self._pending_bundle)
                        self._pending_bundle = None
                    if not self.preserve_motion_on_reset:
                        self.motion = None
                    self.preserve_motion_on_reset = False
                    self._post_speech_hold = 0
                    self._active_audio = None
                    self._speech_recent = 0
                    self._ema_pred = None
                    if self._lip_filter is not None:
                        self._lip_filter.reset()
                    clear_queue(self.asr.output_queue)
                    clear_queue(self.asr.feat_queue)
                    self.asr.frames = [np.zeros(self.chunk, np.float32) for _ in range(LEFT_HIST_CHUNKS + self.opt.r)]
                    for _ in range(self.opt.r):
                        self.asr.output_queue.put(AudioFrameData(np.zeros(self.chunk, np.float32), 1))
                    player = self.output._player
                    clear_queue(player.audio._queue)
                    clear_queue(player.video._queue)
                    for wave, info in self.pending_audio:
                        self.asr.put_audio_frame(wave, info)
                    self.pending_audio.clear()

            self.asr.run_step()
            pcm_window = self.asr.feat_queue.get(timeout=2)
            packets = [self.asr.output_queue.get(timeout=2) for _ in range(self.batch_size)]
            for p in packets:
                if p.type == 0 and p.userdata.get("generation") != generation:
                    p.data = np.zeros(self.chunk, np.float32)
                    p.type = 1
                    p.userdata = {}

            render_at = time.monotonic()
            tokens = [self._advance(packets[i : i + 1]) for i in range(self.batch_size)]
            speaking = [p.type == 0 for p in packets]
            env_alphas = _compute_batch_envelopes(self, packets)
            need_infer = any(a > 1e-3 for a in env_alphas)
            pred = self._infer(tokens, pcm_window, packets=packets) if need_infer else [None] * self.batch_size
            inferred_at = time.monotonic()

            for i, token in enumerate(tokens):
                with self.lock:
                    if generation != self.generation or quit_event.is_set():
                        break
                    self.speaking = speaking[i]
                    self.output.push_video_frame(
                        self._compose(token, pred[i] if env_alphas[i] > 1e-3 else None, env_alphas[i])
                    )
                    self.stats["video_frames"] += 1
                    self.stats["speech_frames"] += int(speaking[i])
                    for p in packets[i : i + 1]:
                        if p.type == 0:
                            if p.userdata.get("status") == "start":
                                self._active_audio = p.userdata.get("id")
                                p.userdata.update(_render_at=render_at, _inferred_at=inferred_at,
                                                  _pushed_at=time.monotonic())
                            if p.userdata.get("end"):
                                self._active_audio = None
                            if getattr(self.opt, "check_alignment", False):
                                offset = (LEFT_HIST_CHUNKS + i) * self.chunk
                                self.stats["alignment_checks"] += 1
                                if not np.array_equal(p.data, pcm_window[offset:offset+self.chunk]):
                                    self.stats["alignment_errors"] += 1
                        elif self._active_audio:
                            self.stats["speech_gaps"] += 1
                        self.output.push_audio_frame((p.data * 32767).clip(-32768, 32767).astype(np.int16), p.userdata)
    except Exception as exc:
        self.error = type(exc).__name__
        self.callback({"error": "实时渲染中断，请重新连接展示。"})
    finally:
        self.speaking = False
        self.output.stop()
