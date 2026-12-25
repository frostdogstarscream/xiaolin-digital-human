"""Only a disposable, non-routed evaluation copy may use a fixed test identity."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch, MagicMock, AsyncMock

from studio_reader import StudioReader, install, install_stream


@patch.dict(os.environ, MULTI_AVATAR_RELEASE_ID='m31-peizong', QWEN_DEMO_PORT='18771')
class StudioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = dict(dialogue_mode='fay_agent', memory_enabled=False, knowledge_enabled=True,
                        revision=1, mcp_enabled=False)
        self.turn = dict(revision=1, avatar_id='peizong')
        self.s = NS(user='fixture:m31', turn=self.turn, closed=False, current_avatar_id=lambda:'peizong',
                    gateway=NS(settings=NS(value=self.cfg)))
        self.r = StudioReader()

    def test_forbidden_when_outside_lab(self):
        self.r.check(self.s,self.turn)
        for key,value in [('memory_enabled',True), ('knowledge_enabled',False), ('mcp_enabled',True),
                          ('revision',2), ('dialogue_mode','qwen_realtime')]:
            with patch.dict(self.cfg,{key:value}), self.assertRaises(PermissionError):
                self.r.check(self.s,self.turn)
        for key,val in [('user','fixture:default'),('current_avatar_id',lambda:'xiaolin'),('closed',True)]:
            with patch.object(self.s,key,val), self.assertRaises(PermissionError):
                self.r.check(self.s,self.turn)
        with patch.dict(os.environ,QWEN_DEMO_PORT='8775'), self.assertRaises(PermissionError):
            self.r.check(self.s,self.turn)
        with self.assertRaises(PermissionError):
            self.r.check(self.s,dict(self.turn))

    async def test_revocation_during_read(self):
        async def read():
            self.cfg['knowledge_enabled']=False
            return b'{"status":"ok","matches":[]}'
        tx=MagicMock(drain=AsyncMock(),wait_closed=AsyncMock())
        with patch('asyncio.open_unix_connection',create=True,new=AsyncMock(return_value=(NS(readline=read),tx))):
            with self.assertRaises(PermissionError):
                await self.r.lookup(self.s,self.turn,'test')
        tx.close.assert_called_once()

    def test_lab_copy_only_and_patch_compatibility(self):
        repo=Path(__file__).resolve().parents[3]
        sub=Path('avatar-2d/experiments/qwen-realtime-v2')
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()
            dst=root/sub
            dst.mkdir(parents=True)
            for name in ('gateway50.py','fay_bridge.py'):
                shutil.copyfile(repo/sub/name,dst/name)
            shutil.copyfile(repo/'ai-knowledge/experiments/m31/m31_runtime.py',dst/'m31_runtime.py')
            for func in (install,install_stream):
                with self.assertRaises(RuntimeError):
                    func(root)
                with patch.object(type(root),'is_relative_to',return_value=True):
                    func(root)
                patched=(dst/'gateway50.py').read_text('utf-8')
                self.assertIn('self._attach_legacy_media(aid,AVATARS,check_alignment=True)',patched)
                self.assertIn("if routes is not None:raise RuntimeError('Unsupported lab renderer')",patched)
                with patch.object(type(root),'is_relative_to',return_value=True),self.assertRaises(ValueError):
                    func(root)
