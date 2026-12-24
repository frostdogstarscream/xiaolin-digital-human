"""Streaming mouth conditioning for Peizong D, using only the current 44 PCM chunks."""
import os

import numpy as np


# The existing renderer provides 30 history, four output and ten preview chunks.
# Five-frame peak detection protects short consonants. Limit the centre of the
# Hann kernel to spread the model's steep closed -> teeth transition over time.
_KERNEL = np.minimum(np.hanning(15)[1:-1].astype(np.float32), 0.44)
_KERNEL /= _KERNEL.sum()
_RADIUS = len(_KERNEL) // 2 + 2


def _lip_coordinates():
    # In the aligned V5 256-pixel face. Taper to identity before the mask
    # boundary, including the nose and chin, so adjacent skin stays fixed.
    y, x = np.mgrid[:88, :160].astype(np.float32)
    falloff = np.clip((1 - ((x - 80) / 75)**2 - ((y - 44) / 43)**2) / .52, 0, 1)
    return x, y, falloff * falloff * (3 - 2 * falloff)


_X, _Y, _FALLOFF = _lip_coordinates()


def stabilize_lip_line(predictions, weights):
    """Compensate V5's transient upward lip motion during anchor interpolation."""
    import cv2
    for face, weight in zip(predictions, weights):
        if not .04 < weight < .98:
            continue
        t = (weight - .04) / .94
        # The D clip shows the lift peaking halfway through the gate.
        # Apply the same displacement to both lips, never accumulate offsets.
        dy = 1.8 * (4 * t * (1 - t))**2
        if dy < 1 / 32:
            continue
        region = face[125:213, 48:208]
        region[:] = cv2.remap(region, _X, _Y - dy * _FALLOFF, cv2.INTER_CUBIC,
                              borderMode=cv2.BORDER_REPLICATE)


def speech_weights(pcm, chunk, center, count):
    """Evaluate the same centred gate across packet, pause and batch boundaries."""
    samples = pcm.reshape(-1, chunk)[center - _RADIUS:center + count + _RADIUS]
    if len(samples) != count + 2 * _RADIUS:
        raise ValueError("Insufficient context for Peizong lip conditioning")
    rms = np.sqrt(np.mean(samples * samples, axis=1))
    # Preserve the original silence floor but reach full strength at 0.0065
    # RMS. This operates on the model response only. Do not change its PCM.
    energy = np.clip((rms - 0.0025) / 0.004, 0.0, 1.0)
    peaks = np.lib.stride_tricks.sliding_window_view(energy, 5).max(axis=1)
    return np.convolve(peaks, _KERNEL, "valid").clip(0, 1).tolist()


class LipStability:
    """One per presenter. Never keep visitor data or history on the shared encoder."""

    @classmethod
    def for_bundle(cls, bundle, batch_size, right):
        if (os.getenv("PEIZONG_LIP_STABILITY") == "1"
                and bundle.avatar_id == "peizong"
                and bundle.lipsync_model == "peizong-v2-dit-256gan-v5"
                and (bundle.transition_plan or {}).get("version") == "peizong-phase1-D-hair"
                and bundle.w_closed_t is not None and batch_size == 4 and right == 10):
            return cls()
        return None

    def __init__(self):
        self._mix = None
        self.reset()

    def reset(self):
        self._preview = None

    def extract(self, encoder, pcm, center):
        # One encoder call, just like the baseline. Selecting ten windows from
        # the existing hidden states covers centres -1..8. The last one ends
        # at sample chunk 43. No extra audio is queued or requested.
        w = encoder.extract_batch_windows(pcm, batch_size=10, center_start=center - 1)
        smooth = 0.2 * (w[2:] + w[:-2]) + 0.6 * w[1:-1]
        current = smooth[:4]
        if self._preview is not None:
            # Same four timestamps, two overlapping Whisper contexts. Never
            # interpolate an output face with the preceding batch's last pose.
            if self._mix is None:
                self._mix = w.new_tensor([0.68, 0.36, 0.12, 0.0]).view(4, 1, 1, 1)
            current = current.lerp(self._preview, self._mix)
        self._preview = smooth[4:].clone()
        return current
