"""Read-only shared assets and prewarmed per-role models. No per-frame lookup."""
from types import MappingProxyType
import time


class RenderAssets:
    def __init__(self, profiles, device, dtype, encoder_factory, bundle_factory):
        if not profiles:
            raise ValueError('Empty material selection')
        started = time.perf_counter()
        ids = [p.avatar_id for p in profiles]
        if any(not key for key in ids) or len(set(ids)) != len(ids):
            raise ValueError('Invalid avatar scope')
        for field in ('profile_path', 'cache_dir', 'ckpt_path'):
            if len({getattr(p, field).resolve() for p in profiles}) != len(ids):
                raise ValueError('Shared role-specific resource: ' + field)
        self.device, self.dtype = device, dtype
        self.default_avatar_id = ids[0]
        self.bundles = MappingProxyType({})
        self.whisper_50hz = encoder_factory()
        ready = {}
        for profile in profiles:
            bundle = bundle_factory(profile, device, dtype, self.whisper_50hz)
            if (bundle.avatar_id != profile.avatar_id or bundle.lipsync_model != profile.lipsync_model):
                raise ValueError('Unexpected avatar weights')
            ready[profile.avatar_id] = bundle
        self.bundles = MappingProxyType(ready)
        self.warmup_ms = round(1000 * (time.perf_counter() - started), 1)

    def available_avatars(self):
        return list(self.bundles)

    def bundle(self, avatar_id=None):
        key = self.default_avatar_id if avatar_id is None else avatar_id
        if key not in self.bundles:
            raise ValueError('Unknown avatar bundle')
        return self.bundles[key]

    def frame(self, name, index, avatar_id=None):
        return self.bundle(avatar_id).frame(name, index)

    def __getattr__(self, name):
        # Compatibility for the legacy single-avatar presenter.
        if name.startswith('_') or not vars(self).get('bundles'):
            raise AttributeError(name)
        return getattr(self.bundle(), name)

    def close(self):
        # Drop only our references. A frame view may outlive its presenter.
        self.bundles = MappingProxyType({})
        self.whisper_50hz = None


def load_clips(bundle, load_array, read_coords, smooth):
    """Validate each map once, before the renderer becomes available."""
    count = int((bundle.transition_plan or {}).get('bridge_frames', 22))
    items = [bundle.profile['idle'], *bundle.profile['actions']]
    if bundle.transition_plan:
        items.append({'id': 'transitions'})
    for item in items:
        name = item['id']
        if (not name or name in ('.', '..') or '/' in name or '\\' in name
                or ':' in name or name in bundle.clips):
            raise ValueError('Invalid or duplicate motion clip')
        directory = bundle.cache / name
        coords = read_coords(directory / 'coords.json')
        frames = load_array(directory / 'frames.npy', mmap_mode='r', allow_pickle=False)
        if (not coords or frames.shape != (len(coords), 1920, 1080, 3)
                or frames.dtype != 'uint8' or frames.flags.writeable):
            raise ValueError('Material geometry or index mismatch: ' + name)
        bundle.clips[name] = (directory, coords)
        bundle.full_frames[name] = frames
        if bundle.smooth_boxes is not None:
            bundle.smooth_boxes[name] = smooth(coords, name, bridge_frames=count, sigma=1.5)
    if 'idle' not in bundle.clips:
        raise ValueError('Missing idle clip')
