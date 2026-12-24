"""Formal 50 fps Multi-Avatar DiT-v2 (Sonic 512->256px Dual-Reference PatchGAN Student) + RIFE renderer.
Supports live zero-drop WebRTC switching between:
  - xiaolin (4 actions, original Xiaolin DiT-v2 weights)
  - peizong (5 actions, Peizong DiT-v2 v5 weights + silent-Whisper closed-mouth anchor + sub-pixel box smoothing + Lab-L crispness + pure-black protection)
"""
import json
import math
import queue
import os
import sys
import time
import types
from itertools import islice
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "presenter-v2-1080"))
DIT_ASSETS_DIR = Path(os.environ.get("XIAOLIN_DIT_V2_DIR", "/formal/dit-v2-assets"))
sys.path.insert(0, str(DIT_ASSETS_DIR))
sys.path.insert(0, str(HERE))

import live_engine_v2 as previous
import cv2
import numpy as np
import torch
import torch.nn.functional as F
from transformers import AutoFeatureExtractor, WhisperModel

cv2.setNumThreads(1)
from server import webrtc
from idle_scheduler import IdleScheduler
from lip_stability import LipStability, speech_weights, stabilize_lip_line
try:
    from render50_dit_v2 import render, LEFT_HIST_CHUNKS
except ImportError:
    from render50 import render, LEFT_HIST_CHUNKS
from xiaolin_student256_gan import (
    XiaolinStudent256UNet,
    get_student_box256,
    build_lower_half_hide_mask_256,
    build_lower_half_compose_alpha_256,
)

ROOT = previous.ROOT
base = previous.base
webrtc.VIDEO_PTIME = 0.02


def desc(frame: np.ndarray) -> np.ndarray:
    return cv2.resize(frame[80:1200, 250:830], (58, 112)).astype(np.float32)


def _smooth_boxes_clip(coords_list: list[list[int]], clip_name: str, bridge_frames: int = 22, sigma: float = 1.5) -> np.ndarray:
    raw = np.array([get_student_box256(c, (1920, 1080)) for c in coords_list], dtype=np.float32)
    kx = np.exp(-0.5 * (np.arange(-5, 6, dtype=np.float32) / sigma) ** 2)
    kx /= kx.sum()

    def _conv(arr: np.ndarray, mode: str) -> np.ndarray:
        if len(arr) == 0:
            return arr
        return np.stack([np.convolve(np.pad(arr[:, c], 5, mode=mode), kx, mode="valid") for c in range(4)], axis=1)

    if clip_name == "idle":
        return _conv(raw, "wrap")
    if clip_name == "transitions" and bridge_frames > 0 and len(raw) % bridge_frames == 0:
        n_bridges = len(raw) // bridge_frames
        chunks = [_conv(raw[b * bridge_frames : (b + 1) * bridge_frames], "edge") for b in range(n_bridges)]
        return np.concatenate(chunks, axis=0)
    return _conv(raw, "edge")


class FastWhisper50Hz:
    """GPU-accelerated 50Hz Whisper-tiny encoder with dynamic-range calibration anchor at t=28.0s
    so quiet/silent streaming windows never suffer log_spec.max()-8.0 floor collapse.
    """
    def __init__(self, model_path: Path, device: str, dtype: torch.dtype):
        self.device = torch.device(device)
        self.dtype = dtype
        fe = AutoFeatureExtractor.from_pretrained(str(model_path), local_files_only=True)
        mel_fb = np.asarray(fe.mel_filters, dtype=np.float32)
        if mel_fb.shape == (201, 80):
            mel_fb = mel_fb.T.copy()
        self.mel_fb = torch.from_numpy(mel_fb).to(self.device)
        self.hann = torch.hann_window(400, device=self.device, dtype=torch.float32)

        self.whisper = WhisperModel.from_pretrained(str(model_path), local_files_only=True)
        self.whisper = self.whisper.to(device=self.device, dtype=self.dtype).eval()
        self.whisper.requires_grad_(False)

        cal_pcm = np.zeros(1600, dtype=np.float32)
        t_cal = np.arange(640, dtype=np.float32) / 16000.0
        cal_pcm[480:1120] = 0.28 * np.sin(2.0 * np.pi * 440.0 * t_cal)
        cal_stft = torch.stft(
            torch.from_numpy(cal_pcm).to(self.device),
            n_fft=400, hop_length=160, win_length=400,
            window=self.hann, center=True, pad_mode="reflect", return_complex=True,
        )
        self.cal_log_cols = (self.mel_fb @ cal_stft.abs()[:, :-1].pow(2)).clamp(min=1e-10).log10()
        self.cal_peak = float(self.cal_log_cols.max().item())

    @torch.inference_mode()
    def extract_batch_windows(self, pcm_1d: np.ndarray, batch_size: int = 4, center_start: int = LEFT_HIST_CHUNKS) -> torch.Tensor:
        wav_t = torch.from_numpy(pcm_1d).to(device=self.device, dtype=torch.float32)
        stft = torch.stft(
            wav_t, n_fft=400, hop_length=160, win_length=400,
            window=self.hann, center=True, pad_mode="reflect", return_complex=True,
        )
        log_spec = (self.mel_fb @ stft.abs()[:, :-1].pow(2)).clamp(min=1e-10).log10()
        gmax = torch.clamp(log_spec.max(), min=self.cal_peak)
        floor_min = gmax - 8.0
        floor_norm = (floor_min + 4.0) / 4.0

        norm_spec = (torch.maximum(log_spec, floor_min) + 4.0) / 4.0
        cal_norm = (torch.maximum(self.cal_log_cols, floor_min) + 4.0) / 4.0

        full_mel = torch.full((1, 80, 3000), float(floor_norm.item()), device=self.device, dtype=self.dtype)
        n_cols = min(2790, norm_spec.shape[1])
        full_mel[0, :, :n_cols] = norm_spec[:, :n_cols].to(self.dtype)
        full_mel[0, :, 2800 : 2800 + cal_norm.shape[1]] = cal_norm.to(self.dtype)

        hs = self.whisper.encoder(full_mel, output_hidden_states=True).hidden_states
        stacked = torch.stack(hs, dim=2)[0]
        wins = [stacked[center_start + i - 4 : center_start + i + 6] for i in range(batch_size)]
        return torch.stack(wins, dim=0)


def step_audio_packets50(self):
    # A complete first burst can replace *unrendered* idle slots in the
    # feature FIFO. Leave two frames for pre-articulation, keep all 44
    # feature frames, and never move already queued audio or video.
    # After a 160 ms trim, the gateway queues 11 packets. Advance two
    # slots in that case, reserving a full batch and all five previews.
    reserve=self.batch_size+self.stride_right_size
    if self.fast_idle and self.stride_right_size==5 and self.queue.qsize()>=reserve+2 and self.parent is not None:
        owner=self.parent
        with owner.lock:
            if not owner.reset_requested.is_set() and not owner._active_audio and not owner._post_speech_hold:
                with self.queue.mutex:
                    head=list(islice(self.queue.queue,reserve+3))
                advance=len(head)-reserve
                if (advance>=2 and head[0].userdata.get('_burst_head') and head[0].userdata.get('status')=='start'
                        and all(p.type==0 and p.userdata.get('generation')==owner.generation
                                and p.userdata.get('id')==head[0].userdata.get('id') for p in head)):
                    with self.output_queue.mutex:
                        fifo=self.output_queue.queue
                        if len(fifo)==5 and all(p.type==1 and not np.any(p.data) for p in fifo):
                            head[0].userdata.update(_advanced=advance,_read_at=time.monotonic())
                            for i in range(advance):
                                packet=self.queue.get_nowait()
                                fifo[5-advance+i]=packet
                                self.frames[-advance+i]=packet.data
    # Share one wait budget across the batch. Four consecutive waits
    # would consume half of an 80 ms render cycle. End may still be in FIFO.
    active=getattr(self.parent,'_active_audio',None) if self.fast_idle else None
    if active:
        with self.output_queue.mutex:
            if any(p.type==0 and p.userdata.get('end') for p in self.output_queue.queue):
                active=None
    deadline=time.monotonic()+.016 if active else None
    # Only commit audio that must play in this batch. A future slot
    # without PCM is a missing preview, not yet an audible gap.
    flexible=self.fast_idle and self.stride_right_size==5
    ready=len(self.frames)-LEFT_HIST_CHUNKS if flexible else self.stride_right_size
    for _ in range(self.batch_size+self.stride_right_size-ready):
        # WebRTC already paces the 50 Hz stream. Avoid waiting 10 ms for
        # each silent slot, especially during the lip-closure inference tail.
        if self.fast_idle and getattr(self.parent, "custom_audiotype", 0) <= 1:
            try:
                wait=max(0.,deadline-time.monotonic()) if deadline is not None else .001
                packet = self.queue.get(timeout=wait)
                if packet.type==0 and packet.userdata.get('end'):
                    deadline=None
            except queue.Empty:
                if flexible and deadline is not None and ready>=self.batch_size:
                    break
                packet = base.AudioFrameData(np.zeros(self.chunk, np.float32), 1)
        else:
            packet = self.get_audio_frame()
        if packet.type == 0 and packet.userdata.get("status") == "start":
            packet.userdata["_read_at"] = time.monotonic()
        self.frames.append(packet.data)
        self.output_queue.put(packet)
        ready+=1
    # Keep the trained window size. The last output token needs five future
    # chunks. Preview the next five, when available, without consuming them.
    if self.fast_idle and self.stride_right_size == 5:
        with self.queue.mutex:
            preview = [p.data for p in islice(self.queue.queue, 5)]
        missing=self.batch_size+10-ready-len(preview)
        pcm_window = np.concatenate(self.frames + preview + [self.preview_silence] * missing)
    else:
        pcm_window = np.concatenate(self.frames)
    self.feat_queue.put(pcm_window)
    self.frames = self.frames[self.batch_size:]


class AvatarBundle:
    """Self-contained 50fps model + material cache + masks + smooth boxes for one avatar."""

    def __init__(
        self,
        avatar_id: str,
        profile_path: Path,
        ckpt_path: Path,
        cache_dir: Path,
        lipsync_model: str,
        device: str,
        dtype: torch.dtype,
        whisper_50hz: FastWhisper50Hz,
        closed_whisper_path: Path | None = None,
        smooth_boxes: bool = False,
        ema_alpha: float = 0.0,
        lab_detail_gain: float = 0.0,
        pure_black_bg: bool = False,
    ):
        self.avatar_id = avatar_id
        self.profile = json.loads(Path(profile_path).read_text(encoding="utf-8"))
        self.device = device
        self.dtype = dtype
        self.lipsync_model = lipsync_model
        self.whisper_50hz = whisper_50hz
        self.ema_alpha = float(ema_alpha)
        self.lab_detail_gain = float(lab_detail_gain)
        self.pure_black_bg = bool(pure_black_bg)

        ckpt = torch.load(Path(ckpt_path), map_location="cpu", weights_only=False)
        self.model = XiaolinStudent256UNet(in_channels=9).to(device=self.device, dtype=self.dtype).eval()
        sd_key = "model_fp16" if "model_fp16" in ckpt else "state_dict"
        self.model.load_state_dict({k: v.to(device=self.device, dtype=self.dtype) for k, v in ckpt[sd_key].items()})
        self.model.requires_grad_(False)

        closed_256 = ckpt["canonical_closed_ref_256"]
        teeth_256 = ckpt["canonical_teeth_ref_256"]
        self.closed_ref_t = (torch.from_numpy(closed_256.transpose(2, 0, 1)).float() / 255.0).unsqueeze(0).to(device=self.device, dtype=self.dtype)
        self.teeth_ref_t = (torch.from_numpy(teeth_256.transpose(2, 0, 1)).float() / 255.0).unsqueeze(0).to(device=self.device, dtype=self.dtype)
        self.dual_refs_t = torch.cat([self.closed_ref_t, self.teeth_ref_t], dim=1)

        self.hide_t = torch.from_numpy(build_lower_half_hide_mask_256().transpose(2, 0, 1)).unsqueeze(0).to(device=self.device, dtype=self.dtype)
        self.compose_alpha_256 = build_lower_half_compose_alpha_256()
        self.compose_alpha_256_sq = np.squeeze(self.compose_alpha_256).astype(np.float32)
        k1d = torch.exp(-0.5 * (torch.arange(-2, 3, device=self.device, dtype=torch.float32) / 1.1) ** 2)
        k1d = k1d / k1d.sum()
        self.unsharp_k2d = (k1d[:, None] @ k1d[None, :]).view(1, 1, 5, 5).to(dtype=self.dtype)

        self.w_closed_t = None
        if closed_whisper_path and Path(closed_whisper_path).exists():
            arr = np.load(closed_whisper_path).astype(np.float32)
            assert arr.shape == (10, 5, 384), f"Unexpected closed whisper shape: {arr.shape}"
            self.w_closed_t = torch.from_numpy(arr).unsqueeze(0).to(device=self.device, dtype=self.dtype)

        self.cache = Path(cache_dir)
        self.idle_plan = json.loads((self.cache / "idle-plan.json").read_text(encoding="utf-8"))
        self.transition_plan = json.loads((self.cache / "transition-plan.json").read_text(encoding="utf-8")) if (self.cache / "transition-plan.json").exists() else None
        bridge_frames = int((self.transition_plan or {}).get("bridge_frames", 22))

        self.full_frames = {}
        self.faces = {}
        self.clips = {}
        self.smooth_boxes = {} if smooth_boxes else None

        items = [self.profile["idle"], *self.profile["actions"]]
        if self.transition_plan:
            items.append({"id": "transitions"})
        for item in items:
            name = item["id"]
            directory = self.cache / name
            coords = json.loads((directory / "coords.json").read_text(encoding="utf-8"))
            self.clips[name] = (directory, coords)
            self.full_frames[name] = np.load(directory / "frames.npy", mmap_mode="r")
            if self.smooth_boxes is not None:
                self.smooth_boxes[name] = _smooth_boxes_clip(coords, name, bridge_frames=bridge_frames, sigma=1.5)

        self.start_descriptors = {
            s["start"]: desc(self.full_frames["idle"][s["start"]]) for s in self.idle_plan["segments"]
        }

        with torch.inference_mode():
            dummy_pcm = np.zeros((LEFT_HIST_CHUNKS + 10 + 4) * 320, dtype=np.float32)
            w_dummy = self.whisper_50hz.extract_batch_windows(dummy_pcm, batch_size=4)
            x_dummy = torch.zeros(4, 9, 256, 256, device=self.device, dtype=self.dtype)
            _ = self.model(x_dummy, w_dummy)
        if self.device == "cuda":
            torch.cuda.synchronize()

    def frame(self, name: str, index: int) -> np.ndarray:
        return self.full_frames[name][index]

    def clip_lengths(self) -> dict[str, int]:
        return {name: len(value[1]) for name, value in self.clips.items()}


class Assets:
    read = staticmethod(previous.Assets.read)

    def __init__(self):
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.dtype = torch.float16 if self.device == "cuda" and os.environ.get("XIAOLIN_50_PRECISION", "fp16") == "fp16" else torch.float32
        torch.set_num_threads(int(os.environ.get("OMP_NUM_THREADS", "4")))
        if self.device == "cuda":
            torch.backends.cudnn.benchmark = os.environ.get("XIAOLIN_CUDNN_BENCHMARK", "1") == "1"

        muse_root = Path(os.environ.get("MUSE_ROOT", "/muse"))
        self.whisper_50hz = FastWhisper50Hz(muse_root / "models/whisper", self.device, self.dtype)

        self.bundles: dict[str, AvatarBundle] = {}
        preview = os.getenv("PEIZONG_PREVIEW") == "1"
        if not preview:
            self.bundles["xiaolin"] = AvatarBundle(
                avatar_id="xiaolin",
                profile_path=ROOT / "assets/presenter-v2-1080/profile.json",
                ckpt_path=Path(os.environ.get("XIAOLIN_DIT_V2_CKPT", str(DIT_ASSETS_DIR / "xiaolin_dit_student256_full_best.pth"))),
                cache_dir=Path(os.environ.get("XIAOLIN_MATERIAL_CACHE", str(ROOT / "runtime/presenter-50fps"))),
                lipsync_model="xiaolin-dit-v2-256gan",
                device=self.device,
                dtype=self.dtype,
                whisper_50hz=self.whisper_50hz,
            )

        peizong_dir = Path(os.environ.get("PEIZONG_DIT_V2_DIR", "/formal/dit-v2-assets-peizong"))
        peizong_cache = Path(os.environ.get("PEIZONG_MATERIAL_CACHE", "/formal/material-cache-peizong"))
        peizong_ckpt = Path(os.environ.get("PEIZONG_DIT_V2_CKPT", str(peizong_dir / "peizong_v2_dit_student256_v5_best.pth")))
        peizong_profile = Path(os.environ.get("PEIZONG_PROFILE_JSON", str(peizong_dir / "profile.json")))
        peizong_whisp = Path(os.environ.get("PEIZONG_CLOSED_WHISPER", str(peizong_dir / "peizong_v2_closed_whisper_5579.npy")))
        if os.environ.get("XIAOLIN_ONLY") != "1" and peizong_ckpt.exists() and (peizong_cache / "complete.json").exists() and peizong_profile.exists():
            self.bundles["peizong"] = AvatarBundle(
                avatar_id="peizong",
                profile_path=peizong_profile,
                ckpt_path=peizong_ckpt,
                cache_dir=peizong_cache,
                lipsync_model="peizong-v2-dit-256gan-v5",
                device=self.device,
                dtype=self.dtype,
                whisper_50hz=self.whisper_50hz,
                closed_whisper_path=peizong_whisp,
                smooth_boxes=True,
                ema_alpha=0.78,
                lab_detail_gain=0.18,
                pure_black_bg=True,
            )

        self.default_avatar_id = "peizong" if preview else "xiaolin"
        if self.default_avatar_id not in self.bundles:
            raise RuntimeError("Missing avatar assets")

    def available_avatars(self) -> list[str]:
        return list(self.bundles.keys())

    def bundle(self, avatar_id: str | None = None) -> AvatarBundle:
        key = avatar_id or self.default_avatar_id
        if key not in self.bundles:
            raise ValueError(f"Unknown avatar bundle: {key}")
        return self.bundles[key]

    def frame(self, name: str, index: int, avatar_id: str | None = None) -> np.ndarray:
        return self.bundle(avatar_id).frame(name, index)

    def __getattr__(self, item):
        return getattr(self.bundles[self.default_avatar_id], item)


class Presenter(previous.Presenter):
    def __init__(self, opt, assets, callback):
        bundle = assets.bundle(getattr(opt, "avatar_id", None)) if hasattr(assets, "bundle") else assets
        super().__init__(opt, bundle, callback)
        assert self.chunk == 320 and self.asr.chunk == 320
        self.asr.fps = 50
        self.asr.fast_idle = (os.environ.get('XIAOLIN_ONLY') == '1' or
                              (os.getenv('PEIZONG_PREVIEW') == '1' and opt.avatar_id == 'peizong'))
        self.asr.preview_silence = np.zeros(self.chunk, np.float32)
        self.stats.update(lookahead_frames=opt.r, alignment_checks=0, alignment_errors=0, speech_gaps=0)
        self._active_audio = None
        self.asr.frames = [np.zeros(self.chunk, np.float32) for _ in range(LEFT_HIST_CHUNKS + self.opt.r)]
        self.asr.run_step = types.MethodType(step_audio_packets50, self.asr)

        self._alpha_cache = {}
        self._post_speech_hold = 0
        self._speech_recent = 0
        self._ema_pred = None
        self._pending_bundle = None
        self.transitions = None

        self._apply_bundle_locked(bundle)

        self._instruments = []
        def instrument(target, name, label):
            original = getattr(target, name)
            def measured(*args, **kwargs):
                began = time.perf_counter()
                try:
                    return original(*args, **kwargs)
                finally:
                    self.stats[label + "_seconds"] = self.stats.get(label + "_seconds", 0.0) + time.perf_counter() - began
                    self.stats[label + "_calls"] = self.stats.get(label + "_calls", 0) + 1
                    elapsed=round((time.perf_counter()-began)*1000,2)
                    self.stats[label+"_max_ms"]=max(elapsed,self.stats.get(label+"_max_ms",0))
            setattr(target, name, measured)
            self._instruments.append((target, name, measured))

        for target, name, label in [
            (self.asr, "run_step", "mel"),
            (self, "_infer", "infer"),
            (self, "_compose", "compose"),
            (self.output, "push_video_frame", "push"),
        ]:
            instrument(target, name, label)

    def release_session_buffers(self):
        # Called once the worker and RTC senders are stopped. Never close or
        # resize a shared frame mapping, a model, or the bundle itself.
        for target, name, wrapper in self._instruments:
            if vars(target).get(name) is wrapper:
                delattr(target, name)
        self._instruments.clear()
        self.pending_audio.clear()
        self._alpha_cache.clear()
        self._lip_filter = None
        self._pending_bundle = self._ema_pred = None
        self.transitions = self.idle_scheduler = None
        self.output._player = None
        for component in (self.asr, self.output, getattr(self, "tts", None)):
            if getattr(component, "parent", None) is self:
                component.parent = None
        for q in (self.asr.queue, self.asr.output_queue, self.asr.feat_queue):
            base.clear_queue(q)

    def _apply_bundle_locked(self, bundle: AvatarBundle):
        self.assets = bundle
        self.model = bundle.model
        self._lip_filter = LipStability.for_bundle(bundle, self.batch_size, self.opt.r)
        self.idle_scheduler = IdleScheduler(bundle.idle_plan["segments"], self._distance)
        self.transitions = None
        if bundle.transition_plan:
            from motion_transitions import MotionTransitions
            self.transitions = MotionTransitions(
                bundle.transition_plan,
                self.idle_scheduler,
                bundle.clip_lengths(),
            )
        self._alpha_cache.clear()
        self._ema_pred = None
        self._speech_recent = 0
        self.motion = None
        self.motion_index = 0
        self.pose = ("idle", 0)
        self.stats.update(
            avatar_id=bundle.avatar_id,
            idle_segment_switches=0,
            video_fps=50,
            lipsync_model=bundle.lipsync_model,
            lip_stability=self._lip_filter is not None,
            material_version=bundle.transition_plan["version"] if bundle.transition_plan else None,
            transition_frames=self.stats.get("transition_frames", 0),
            actions_completed={name: 0 for name in bundle.transition_plan["entries"]} if bundle.transition_plan else {},
        )

    def switch_assets(self, new_bundle: AvatarBundle) -> bool:
        with self.lock:
            if new_bundle is self.assets and self._pending_bundle is None:
                return False
            self._pending_bundle = new_bundle
            self.generation += 1
            self.reset_requested.set()
            self.preserve_motion_on_reset = False
            self._post_speech_hold = 0
            self._speech_recent = 0
            self._ema_pred = None
            self.motion_requested = None
            self.pending_audio.clear()
            base.clear_queue(self.asr.queue)
            if self.transitions:
                self.transitions.cancel_pending()
            self.motion = None
            player = getattr(self.output, "_player", None)
            if player is not None:
                base.clear_queue(player.audio._queue)
                base.clear_queue(player.video._queue)
            return True

    def _compute_speech_weights(self, B: int, pcm_window: np.ndarray, packets) -> list[float]:
        if self._lip_filter is not None:
            return speech_weights(pcm_window, self.chunk, LEFT_HIST_CHUNKS, B)
        n_chunks = len(pcm_window) // self.chunk
        weights = []
        for i in range(B):
            if packets is not None and packets[i].type != 0:
                if self._speech_recent > 0:
                    self._speech_recent -= 1
                weights.append(0.0)
                continue
            center = LEFT_HIST_CHUNKS + i
            c0 = max(0, center - 2)
            c1 = min(n_chunks, center + 3)
            seg = pcm_window[c0 * self.chunk : c1 * self.chunk].reshape(-1, self.chunk) if c1 > c0 else None
            local_rms = float(np.sqrt(np.mean(seg ** 2, axis=1)).max()) if seg is not None and len(seg) else 0.0
            if packets is not None:
                pkt_rms = float(np.sqrt(np.mean(packets[i].data ** 2)))
                if pkt_rms > local_rms:
                    local_rms = pkt_rms
            if local_rms >= 0.0045:
                self._speech_recent = 12
                w = float(np.clip((local_rms - 0.0025) / 0.0065, 0.34, 1.0))
            elif self._speech_recent > 0:
                self._speech_recent -= 1
                w = 0.34
            else:
                w = float(np.clip((local_rms - 0.0025) / 0.0065, 0.0, 0.34))
            weights.append(w)
        return weights

    def _infer(self, tokens, pcm_window: np.ndarray, packets=None):
        started = time.perf_counter()
        B = len(tokens)
        crops = []
        use_smooth = self.assets.smooth_boxes is not None
        for name, index in tokens:
            fr = self.assets.frame(name, index)
            if use_smooth:
                bx1, by1, bx2, by2 = [float(v) for v in self.assets.smooth_boxes[name][index]]
                h_f, w_f = fr.shape[:2]
                ix1 = max(0, int(math.floor(bx1)) - 2)
                iy1 = max(0, int(math.floor(by1)) - 2)
                ix2 = min(w_f, int(math.ceil(bx2)) + 2)
                iy2 = min(h_f, int(math.ceil(by2)) + 2)
                sx, sy = (bx2 - bx1) / 256.0, (by2 - by1) / 256.0
                M_c2roi = np.array([[sx, 0.0, (bx1 - ix1) + 0.5 * sx - 0.5], [0.0, sy, (by1 - iy1) + 0.5 * sy - 0.5]], dtype=np.float32)
                crops.append(
                    cv2.warpAffine(
                        fr[iy1:iy2, ix1:ix2], M_c2roi, (256, 256),
                        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                        borderMode=cv2.BORDER_REPLICATE,
                    )
                )
            else:
                bx1, by1, bx2, by2 = get_student_box256(self.assets.clips[name][1][index], fr.shape)
                crops.append(cv2.resize(fr[by1:by2, bx1:bx2], (256, 256), interpolation=cv2.INTER_LINEAR))

        with torch.inference_mode():
            if self._lip_filter is not None and B == 4:
                w_batch = self._lip_filter.extract(self.assets.whisper_50hz, pcm_window, LEFT_HIST_CHUNKS)
            else:
                if self._lip_filter is not None:
                    self._lip_filter.reset()
                w_batch = self.assets.whisper_50hz.extract_batch_windows(pcm_window, batch_size=B, center_start=LEFT_HIST_CHUNKS)
            sw = None
            if self.assets.w_closed_t is not None:
                sw = self._compute_speech_weights(B, pcm_window, packets)
                sw_t = torch.tensor(sw, device=self.assets.device, dtype=self.assets.dtype).view(B, 1, 1, 1)
                w_batch = sw_t * w_batch + (1.0 - sw_t) * self.assets.w_closed_t.expand(B, -1, -1, -1)
            s_t = torch.from_numpy(np.asarray(crops).transpose(0, 3, 1, 2)).to(device=self.assets.device, dtype=self.assets.dtype) / 255.0
            inp = torch.cat([s_t * (1.0 - self.assets.hide_t), self.assets.dual_refs_t.expand(B, -1, -1, -1)], dim=1)
            pred_t = self.model(inp, w_batch).clamp(0.0, 1.0)
            if self.assets.ema_alpha > 0.0:
                a_ema = self.assets.ema_alpha
                ema_cur = self._ema_pred
                outs = []
                for i in range(B):
                    cur = pred_t[i : i + 1]
                    # Keep the original detail during full-strength speech.
                    transition = self._lip_filter is not None and sw is not None and 0.0 < sw[i] < 0.99
                    alpha = 0.68 if transition else a_ema
                    ema_cur = cur if (ema_cur is None or not isinstance(ema_cur, torch.Tensor)) else (alpha * cur + (1.0 - alpha) * ema_cur)
                    outs.append(ema_cur)
                self._ema_pred = ema_cur
                pred_t = torch.cat(outs, dim=0)
            if self.assets.lab_detail_gain > 0.0:
                luma = 0.114 * pred_t[:, 0:1] + 0.587 * pred_t[:, 1:2] + 0.299 * pred_t[:, 2:3]
                blur = F.conv2d(F.pad(luma, (2, 2, 2, 2), mode="replicate"), self.assets.unsharp_k2d)
                pred_t = (pred_t + self.assets.lab_detail_gain * (luma - blur)).clamp(0.0, 1.0)
            if self.assets.smooth_boxes is not None:
                pred = (pred_t.float() * 255.0 + 0.5).to(torch.uint8).permute(0, 2, 3, 1).cpu().numpy()
            else:
                pred = (pred_t.float() * 255.0).byte().permute(0, 2, 3, 1).cpu().numpy()

        if self._lip_filter is not None and sw is not None:
            stabilize_lip_line(pred, sw)
        self.stats["inference_seconds"] += time.perf_counter() - started
        self.stats["inference_frames"] += B
        return pred

    def _compose(self, token, prediction, env_alpha: float = 1.0):
        name, index = token
        frame = self.assets.frame(name, index)
        if prediction is None or env_alpha <= 1e-3:
            self._ema_pred = None
            if self._lip_filter is not None:
                self._lip_filter.reset()
            return frame

        frame = frame.copy()
        if self.assets.smooth_boxes is not None:
            bx1, by1, bx2, by2 = [float(v) for v in self.assets.smooth_boxes[name][index]]
            h_f, w_f = frame.shape[:2]
            ix1 = max(0, int(math.floor(bx1)) - 2)
            iy1 = max(0, int(math.floor(by1)) - 2)
            ix2 = min(w_f, int(math.ceil(bx2)) + 2)
            iy2 = min(h_f, int(math.ceil(by2)) + 2)
            rw, rh = ix2 - ix1, iy2 - iy1
            sx, sy = (bx2 - bx1) / 256.0, (by2 - by1) / 256.0
            M_c2roi = np.array(
                [[sx, 0.0, (bx1 - ix1) + 0.5 * sx - 0.5], [0.0, sy, (by1 - iy1) + 0.5 * sy - 0.5]],
                dtype=np.float32,
            )
            pt_roi = cv2.warpAffine(prediction, M_c2roi, (rw, rh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            al_roi = cv2.warpAffine(
                self.assets.compose_alpha_256_sq,
                M_c2roi,
                (rw, rh),
                flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_CONSTANT,
                borderValue=0.0,
            )
            roi_u8 = np.ascontiguousarray(frame[iy1:iy2, ix1:ix2])
            al_u16 = (al_roi * (256.0 * float(env_alpha)) + 0.5).clip(0.0, 256.0).astype(np.uint16)
            if self.assets.pure_black_bg:
                al_u16[(roi_u8[:, :, 0] | roi_u8[:, :, 1] | roi_u8[:, :, 2]) == 0] = 0
            a3 = al_u16[:, :, None]
            frame[iy1:iy2, ix1:ix2] = ((pt_roi.astype(np.uint16) * a3 + roi_u8.astype(np.uint16) * (256 - a3) + 128) >> 8).astype(np.uint8)
            return frame

        bx1, by1, bx2, by2 = get_student_box256(self.assets.clips[name][1][index], frame.shape)
        bw, bh = bx2 - bx1, by2 - by1
        key = (bh, bw)
        if key not in self._alpha_cache:
            self._alpha_cache[key] = cv2.resize(self.assets.compose_alpha_256, (bw, bh), interpolation=cv2.INTER_LINEAR)[..., None]
        alpha = self._alpha_cache[key] if env_alpha >= 0.999 else (self._alpha_cache[key] * float(env_alpha))
        patch = cv2.resize(prediction, (bw, bh), interpolation=cv2.INTER_LINEAR)
        frame[by1:by2, bx1:bx2] = (patch * alpha + frame[by1:by2, bx1:bx2] * (1.0 - alpha)).astype(np.uint8)
        return frame

    def _distance(self, token, index):
        return np.mean(np.abs(desc(self.assets.frame(*token)) - self.assets.start_descriptors[index]))

    def flush_talk(self, preserve_motion: bool = False):
        with self.lock:
            self.generation += 1
            self.reset_requested.set()
            self.preserve_motion_on_reset = preserve_motion
            self._post_speech_hold = 0
            self._speech_recent = 0
            self._ema_pred = None
            self.motion_requested = None
            self.pending_audio.clear()
            base.clear_queue(self.asr.queue)
            if self.transitions:
                if not preserve_motion:
                    self.transitions.cancel_pending()
                self.preserve_motion_on_reset = preserve_motion or bool(self.transitions.action)
                self.motion = self.transitions.action
            elif not preserve_motion:
                self.motion = None
            player = getattr(self.output, "_player", None)
            if player is not None:
                base.clear_queue(player.audio._queue)
                base.clear_queue(player.video._queue)

    def _advance(self, packets):
        if self.transitions:
            from motion_transitions import advance
            with self.lock:
                return advance(self, packets)
        for packet in packets:
            info = packet.userdata
            if info.get("status") == "start" and info.get("action") in self.assets.clips and info["action"] != "idle":
                self.motion = info["action"]
                self.motion_index = 0
                self.stats["last_motion"] = self.motion
                info["motion_start"] = self.motion
        with self.lock:
            if self.motion_requested:
                self.motion = self.motion_requested
                self.motion_index = 0
                self.stats["last_motion"] = self.motion
                self.motion_requested = None
        if self.motion:
            self.pose = (self.motion, self.motion_index)
            self.motion_index += 1
            self.stats["motion_frames"] += 1
            if self.motion_index == len(self.assets.clips[self.motion][1]):
                self.motion = None
        else:
            index = self.idle_scheduler.next(self.pose, from_action=self.pose[0] != "idle")
            self.pose = ("idle", index)
            self.stats["idle_frames"] += 1
            self.stats["idle_loops"] = self.idle_scheduler.completed
            self.stats["idle_segment_switches"] = len(self.idle_scheduler.history)
        return self.pose

    render = render


def options(sessionid='', avatar_id='xiaolin'):
    opt = previous.options(sessionid)
    opt.avatar_id = avatar_id
    if os.environ.get('XIAOLIN_ONLY') == '1' and avatar_id == 'xiaolin':
        opt.r = 5
    return opt


RTCManager = previous.RTCManager
session_manager = previous.session_manager
