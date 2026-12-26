"""Offline LiteAvatar Audio2Mouth worker. No gallery, persona or voice weights."""
import contextlib
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time

EXPECTED = {
    "model_1.onnx": "312f0213a23a1c17ecb66f9edf8413b8ef193c0d4d2f5f9dd6714a178492c34c",
    "speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-pytorch/model.pb":
        "5bba782a5e9196166233b9ab12ba04cadff9ef9212b4ff6153ed9290ff679025",
}
MAX_SAMPLES = 16000 * 30


def analysis_samples(count):
    """Avoid losing the last requested pose at the model's last 1 s window.

    The CPU backend floors both len(audio)/16000*30 and (frames/30-1)*30.
    In particular 42 requested frames can yield only 11+30. Allow enough
    right context for the backend, then transmit exactly the requested count.
    """
    if type(count) is not int or not 1 <= count <= MAX_SAMPLES * 30 // 16000:
        raise ValueError("Invalid frame count")
    frames = max(30, count)
    for goal in range(frames, frames + 3):
        need = (goal * 16000 + 29) // 30
        actual = int(need / 16000 * 30)
        if actual >= count and int((actual / 30 - 1) * 30) + 30 >= count:
            return need
    raise ValueError("Insufficient inference context")


def load(vendor, threads=2):
    for name, expected in EXPECTED.items():
        digest = sha256()
        with (vendor / "weights" / name).open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise ValueError("Unrecognized LiteAvatar model")
    # Only this child changes CWD. All model paths are relative upstream.
    os.chdir(vendor)
    sys.path[:0] = [str(vendor), str(Path(__file__).resolve().parents[2] / "tools")]
    os.environ.update(CUDA_VISIBLE_DEVICES="", HF_HUB_OFFLINE="1",
                      TRANSFORMERS_OFFLINE="1", OMP_NUM_THREADS="2")
    from windows_runtime import prepare_runtime
    prepare_runtime()
    import setuptools  # Python 3.12 distutils compatibility for the vendor modules
    import torch
    torch.set_num_threads(threads)
    from audio2mouth_cpu import Audio2Mouth
    return Audio2Mouth(False)


def send(channel, **data):
    channel.write(json.dumps(data, allow_nan=False, separators=(",", ":")) + "\n")
    channel.flush()


def limit_ort(model, vendor):
    """Single isolated worker only. Reopen the verified model before any input."""
    import onnxruntime as ort

    def interface(session):
        return tuple((v.name, v.type, tuple(v.shape))
                     for v in (*session.get_inputs(), *session.get_outputs()))

    if (model.audio2mouth_model.get_providers() != ['CPUExecutionProvider']
            or model.audio2mouth_model.get_session_options().intra_op_num_threads != 0):
        raise ValueError("Unexpected original CPU session")
    expected = interface(model.audio2mouth_model)
    # Drop the vendor default before constructing the alternate CPU pool.
    # The existing model path was verified by load() in this same child.
    model.audio2mouth_model = None
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    session = ort.InferenceSession(str(vendor / 'weights' / 'model_1.onnx'),
                                   sess_options=options, providers=['CPUExecutionProvider'])
    if (session.get_providers() != ['CPUExecutionProvider'] or interface(session) != expected
            or session.get_session_options().intra_op_num_threads != 4):
        raise ValueError("Unexpected replacement CPU session")
    model.audio2mouth_model = session


def main():
    started = time.perf_counter()
    channel = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):
        if sys.argv[2:] not in ([], ["2"], ["4"], ["2", "ort4"]):
            raise ValueError("Expected a registered CPU setting")
        vendor = Path(sys.argv[1]).resolve(strict=True)
        model = load(vendor, int(sys.argv[2]) if len(sys.argv) > 2 else 2)
        if len(sys.argv) == 4:
            limit_ort(model, vendor)
        import numpy as np
        import torch
        send(channel, ready=True, fps=30, threads=torch.get_num_threads(),
             loaded_ms=round((time.perf_counter()-started)*1000),
             ort_threads=model.audio2mouth_model.get_session_options().intra_op_num_threads,
             device=model.audio2mouth_model.get_providers()[0])
        while prefix := sys.stdin.buffer.read(4):
            samples = int.from_bytes(prefix, "big")
            if len(prefix) != 4 or not 0 < samples <= MAX_SAMPLES:
                raise ValueError("Invalid PCM length")
            raw = sys.stdin.buffer.read(samples * 2)
            if len(raw) != samples * 2:
                raise EOFError("Truncated PCM")
            started = time.perf_counter()
            # Very short utterances need sufficient analysis context. Trim output
            # to ceil(samples * fps / 16000) and never change the playback clock.
            pcm = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768
            count = (samples * 30 + 15999) // 16000
            need = analysis_samples(count)
            with torch.inference_mode():
                poses, _, _ = model.inference(input_audio=np.pad(pcm, (0, need - samples)))
            if len(poses) < count:
                raise RuntimeError("Incomplete pose sequence")
            frames = [[round(float(row[str(i)]), 6) for i in range(32)] for row in poses[:count]]
            send(channel, count=len(frames), frames=frames,
                 elapsed_ms=round((time.perf_counter()-started)*1000, 2),
                 independent=not any(k in sys.modules for k in
                                     ("server.webrtc", "gateway50", "engine50", "lite_avatar")))


if __name__ == "__main__":
    main()
