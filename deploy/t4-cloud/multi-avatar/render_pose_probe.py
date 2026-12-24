"""Opt-in GPU parity probe for a temporary D test instance. No media output."""
from hashlib import sha256
import json
from pathlib import Path
import sys

YEAR = 'e225caad1e191c604f15eeee6508c549d7dcf116ee9466e8859c1fbb7c624fba'


def run(pcm, *, observe=None, moving=False):
    if sha256(pcm).hexdigest() != YEAR:
        raise ValueError('Expected the pinned synthetic input')
    root = Path('/formal')
    if not (root / '.validating').is_file() or (root / 'activated.json').exists():
        raise RuntimeError('Trial instance required')
    sys.path.insert(0, str(root / 'avatar-2d/experiments/presenter-50fps'))
    import cv2
    import engine50 as renderer
    import numpy as np
    import torch

    assets = renderer.Assets()
    p = renderer.Presenter(renderer.options('fixed-pose', avatar_id='peizong'), assets, lambda _: None)
    if (p.opt.r != 10 or p.batch_size != 4 or p.chunk != 320 or not p.stats['lip_stability']
            or p.stats['material_version'] != 'peizong-phase1-D-hair' or assets.device != 'cuda'):
        raise RuntimeError('Unexpected D render configuration')
    wave = np.frombuffer(pcm, '<i2').astype(np.float32) / 32768
    blocks = (len(wave)+1279)//1280
    wave = np.pad(wave, (30*320, 14*320))
    frames, lips, motion, sharp = sha256(), sha256(), [], []
    prev = None
    token = ('idle', 0)
    settle = hasattr(p._lip_filter, 'step_envelopes')
    for i in range(blocks):
        segment = wave[i*1280:i*1280+44*320].copy()
        kwargs, alphas = {}, [1.0]*4
        if settle:
            weights = p._compute_speech_weights(4, segment, None)
            values = p._lip_filter.step_envelopes(weights, [True]*4)
            kwargs = dict(sw=weights, settle_alphas=values)
            alphas = p._lip_filter.compose_alphas(values)
        tokens = ([('idle',(i*4+j) % len(assets.clips['idle'][1])) for j in range(4)]
                  if moving else [token]*4)
        for step, (frame_token, prediction, alpha) in enumerate(zip(tokens,p._infer(tokens,segment,**kwargs),alphas)):
            image = p._compose(frame_token, prediction, alpha)
            if image.shape != (1920,1080,3) or image.dtype != np.uint8:
                raise ValueError('Unexpected D image geometry')
            if observe is not None:
                name,index=frame_token
                rect=(assets.smooth_boxes[name][index] if assets.smooth_boxes is not None
                      else renderer.get_student_box256(assets.clips[name][1][index],image.shape))
                observe(i*4+step, image, rect)
            patch = prediction[138:227,57:199]
            frames.update(image.tobytes())
            lips.update(patch.tobytes())
            sharp.append(cv2.Laplacian(cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY),cv2.CV_32F).var())
            if prev is not None:
                motion.append(round(float(cv2.absdiff(patch,prev).mean()),5))
            prev = patch.copy()
    if not motion or np.mean(motion) <= .05:
        raise ValueError('Insufficient motion for timing comparison')
    return dict(frames=4*blocks, full=frames.hexdigest(), lip=lips.hexdigest(),
                sharpness=round(float(np.median(sharp)),5), motion=motion,
                peak_mib=round(torch.cuda.max_memory_allocated()/1048576,1),
                renderer=renderer.render.__module__, settle=settle)


if __name__ == '__main__':
    print('POSE_RESULT',json.dumps(run(Path(sys.argv[1]).read_bytes())))
