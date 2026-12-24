"""Deployment-specific DiT material selection. No model loads at import time."""
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Material:
    avatar_id: str
    profile_path: Path
    ckpt_path: Path
    cache_dir: Path
    lipsync_model: str
    closed_whisper_path: Path | None = None
    smooth_boxes: bool = False
    ema_alpha: float = 0.0
    lab_detail_gain: float = 0.0
    pure_black_bg: bool = False
    stable_version: str | None = None
    prime: bool = False


def materials(root, weights, env):
    preview = env.get('PEIZONG_PREVIEW') == '1'
    single = env.get('XIAOLIN_ONLY') == '1'
    if preview and single:
        raise ValueError('Conflicting renderer scopes')
    profiles = []
    if not preview:
        profiles.append(Material(
            'xiaolin', root / 'assets/presenter-v2-1080/profile.json',
            Path(env.get('XIAOLIN_DIT_V2_CKPT', weights / 'xiaolin_dit_student256_full_best.pth')),
            Path(env.get('XIAOLIN_MATERIAL_CACHE', root / 'runtime/presenter-50fps')),
            'xiaolin-dit-v2-256gan'))
    if not single:
        directory = Path(env.get('PEIZONG_DIT_V2_DIR', '/formal/dit-v2-assets-peizong'))
        cache = Path(env.get('PEIZONG_MATERIAL_CACHE', '/formal/material-cache-peizong'))
        checkpoint = Path(env.get('PEIZONG_DIT_V2_CKPT', directory / 'peizong_v2_dit_student256_v5_best.pth'))
        profile = Path(env.get('PEIZONG_PROFILE_JSON', directory / 'profile.json'))
        if checkpoint.is_file() and (cache / 'complete.json').is_file() and profile.is_file():
            profiles.append(Material(
                'peizong', profile, checkpoint, cache, 'peizong-v2-dit-256gan-v5',
                Path(env.get('PEIZONG_CLOSED_WHISPER', directory / 'peizong_v2_closed_whisper_5579.npy')),
                smooth_boxes=True, ema_alpha=.78, lab_detail_gain=.18, pure_black_bg=True,
                stable_version='peizong-phase1-D-hair' if env.get('PEIZONG_LIP_STABILITY') == '1' else None,
                prime=preview))
        elif preview:
            raise RuntimeError('Incomplete material for selected avatar')
    return tuple(profiles)


def session_options(opt, avatar_id, env):
    opt.avatar_id = avatar_id
    if env.get('XIAOLIN_ONLY') == '1' and avatar_id == 'xiaolin':
        opt.r = 5
    return opt
