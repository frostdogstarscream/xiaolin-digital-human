"""Exercise asset ownership, D parameters and clip geometry without a GPU."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import sys
import unittest
from unittest.mock import Mock

import numpy as np

sys.path.insert(0, str(Path(__file__).parent/'presenter-50fps'))
try:
    from render_assets import RenderAssets, load_clips
    from render_profiles import Material, materials, session_options
finally:
    sys.path.pop(0)


class ResourceOwnership(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        self.profile = Material('one', root/'profile', root/'model', root/'cache', 'one-v1')

    def test_d_manifest_never_substitutes_a_different_avatar(self):
        env = dict(PEIZONG_PREVIEW='1', PEIZONG_LIP_STABILITY='1',
                   PEIZONG_DIT_V2_DIR=str(self.root), PEIZONG_MATERIAL_CACHE=str(self.root))
        with self.assertRaises(RuntimeError):
            materials(self.root,self.root,env)
        for f in ('profile.json','complete.json','peizong_v2_dit_student256_v5_best.pth'):
            (self.root/f).touch()
        profile, = materials(self.root,self.root,env)
        self.assertEqual(profile.avatar_id,'peizong')
        self.assertEqual(profile.stable_version,'peizong-phase1-D-hair')
        self.assertEqual((profile.ema_alpha,profile.lab_detail_gain),(.78,.18))
        self.assertTrue(profile.prime and profile.pure_black_bg and profile.smooth_boxes)
        self.assertEqual(session_options(NS(r=10), 'peizong',env).r,10)
        with self.assertRaises(ValueError):
            materials(self.root,self.root,dict(env,XIAOLIN_ONLY='1'))

    def test_warm_once_fail_closed_and_retire_by_reference(self):
        encoder = Mock(return_value=object())
        second = Material('two',self.root/'p2',self.root/'m2',self.root/'c2','two-v1')
        def build(profile,device,dtype,shared):
            self.assertIs(shared,encoder.return_value)
            return NS(avatar_id=profile.avatar_id,lipsync_model=profile.lipsync_model,model=object())
        create = Mock(side_effect=build)
        for name in ('profile_path','ckpt_path','cache_dir','avatar_id'):
            with self.assertRaises(ValueError):
                RenderAssets([self.profile,replace(second, **{name:getattr(self.profile,name)})],
                             'cuda','fp16',encoder,create)
        encoder.assert_not_called()
        assets = RenderAssets([self.profile,second], 'cuda','fp16',encoder,create)
        active = assets.bundle('one')
        self.assertIsNot(active.model,assets.bundle('two').model)
        self.assertIs(active,assets.bundle('one'))
        self.assertEqual(create.call_count,2)
        encoder.assert_called_once()
        with self.assertRaises(ValueError):
            assets.bundle('')
        with self.assertRaises(TypeError):
            assets.bundles['two'] = active
        assets.close()
        assets.close()
        self.assertEqual(active.avatar_id,'one')
        self.assertEqual(assets.available_avatars(),[])

    def test_invalid_motion_indices_and_geometry_fail_during_load(self):
        def bundle(name):
            return NS(profile={'idle':{'id':'idle'},'actions':[{'id':name}]},
                      transition_plan=None,cache=self.root,clips={},full_frames={},smooth_boxes=None)
        frame = np.broadcast_to(np.zeros(1,np.uint8),(1,1920,1080,3))
        loader = Mock(return_value=frame)
        current = bundle('wave')
        load_clips(current,loader,lambda path:[[0,0,5,5]],None)
        self.assertIs(current.full_frames['idle'],frame)
        loader.assert_called_with(self.root/'wave'/'frames.npy',mmap_mode='r',allow_pickle=False)
        for name in ['../other','idle','a/b','..']:
            with self.assertRaises(ValueError):
                load_clips(bundle(name),loader,lambda p:[[]],None)
        with self.assertRaises(ValueError):
            load_clips(bundle('action'),loader,lambda p:[[],[]],None)
        with self.assertRaises(ValueError):
            load_clips(bundle('action'),Mock(return_value=frame[:,:960]),lambda p:[[]],None)
