import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile
import rtc_lab_series as tool


class OfflineSeries(unittest.TestCase):
    def test_only_registered_trials_and_arguments(self):
        for key,size,inputs in [('U',32,29),('Q',16,37),('V',48,37),('H',64,30)]:
            plan=tool.orders(key)
            self.assertEqual(len(plan),size)
            self.assertEqual(len(tool.names(key)),inputs)
            self.assertTrue(all(p==Path(p).name for p in tool.names(key)))
            self.assertEqual([p['slot']for p in plan],[f'{key}{i+1:02}' for i in range(size)])
            for item in plan:
                cmd=tool.command(key,item)
                self.assertIn('year.pcm',cmd)
                self.assertIn('card.mp4',cmd)
                self.assertFalse(any('http' in x or 'ssh' in x for x in cmd))
                if key=='H':
                    self.assertIn('direct',cmd)
                    self.assertEqual(cmd[-6:],['--gap',item['mode'],'--condition',item['arm'],
                                              '--offset',item['offset_ms']])
                elif key=='U':
                    self.assertEqual(cmd[-4:],['--gap',item['mode'],'--condition',item['arm']])
                else:
                    self.assertEqual(cmd[-2:],['--queue',item['queue']])
        with self.assertRaises(ValueError):
            tool.names('X')

    def test_audit_only_uses_exact_registered_legacy_recipe(self):
        from hashlib import sha256
        old={'rtc_lab.py':'c'*64}
        current={'rtc_lab.py':'d'*64}
        digest=sha256(json.dumps(old,sort_keys=True).encode()).hexdigest()
        plan=tool.orders('U')
        with tempfile.TemporaryDirectory()as temp, patch.object(tool,'prepare',return_value=(plan,current)), \
                patch('rtc_gap_audit.audit',return_value=([{'state':'measured'}],[{'state':'paired'}])) as audit:
            base=Path(temp)
            folder=base/'run01'
            folder.mkdir()
            (folder/'plan.json').write_text(json.dumps(dict(plan=tool.wire(plan,'U'),files=old)))
            (folder/'U01.json').write_text(json.dumps(dict(slot='U01',rc=0)))
            with self.assertRaises(ValueError):
                tool.audit('U',base,base/'reports')
            audit.assert_not_called()
            with patch.dict(tool.LEGACY,{'U':digest}):
                self.assertTrue(tool.audit('U',base,base/'reports'))
                with self.assertRaises(ValueError):
                    tool.progress('U',plan,current,[folder])

    def test_partial_batch_cannot_skip_over_a_failure_or_use_different_inputs(self):
        plan=tool.orders('U')
        files={'rtc_lab.py':'a'*64}
        with tempfile.TemporaryDirectory()as temp:
            folder=Path(temp)/'run01'
            folder.mkdir()
            (folder/'plan.json').write_text(json.dumps(dict(plan=tool.wire(plan,'U'),files=files)))
            (folder/'U01.json').write_text(json.dumps(dict(slot='U01',rc=1)))
            self.assertEqual(tool.progress('U',plan,files,[folder]),1)
            with self.assertRaises(ValueError):
                tool.progress('U',plan,{},[folder])
            (folder/'U03.json').write_text(json.dumps(dict(slot='U03',rc=0)))
            with self.assertRaises(ValueError):
                tool.progress('U',plan,files,[folder])

    def test_run_resumes_at_next_position_and_preserves_failed_record(self):
        plan=tool.orders('Q')
        def emit(key,item):
            return dict(slot=item['slot'],rc=int(item['slot']=='Q01'),stderr=0,elapsed=1)
        with tempfile.TemporaryDirectory()as base,patch.object(tool,'gpu'), \
                patch.object(tool,'prepare',return_value=(plan,{})),patch.object(tool,'execute',side_effect=emit):
            dest=Path(base)/'log'
            with self.assertRaises(RuntimeError):
                tool.run('Q',dest)
            old=(dest/'run01/Q01.json').read_bytes()
            tool.run('Q',dest,2)
            self.assertEqual((dest/'run01/Q01.json').read_bytes(),old)
            self.assertEqual(tool.progress('Q',plan,{},tool.batch_dirs(dest)),3)
            self.assertTrue((dest/'run02/Q03.json').exists())
            with self.assertRaises(ValueError):
                tool.run('Q',dest,0)
            (Path(base)/'log.running').touch()
            with self.assertRaises(FileExistsError):
                tool.run('Q',dest,1)

    def test_health_and_worker_guards(self):
        import subprocess
        with patch.object(tool.sys,'platform','win32'),patch.dict(tool.os.environ,{'CUDA_VISIBLE_DEVICES':'0'}), \
                patch.object(tool.subprocess,'run')as invoke:
            for line in (b'NVIDIA GeForce RTX 4090, 26, 23000',b'T4, 0, 12000',b'RTX 4090, 1, 8191'):
                invoke.return_value=subprocess.CompletedProcess([],0,stdout=line)
                with self.assertRaises(ValueError):
                    tool.gpu()
            invoke.return_value=subprocess.CompletedProcess([],0,stdout=b'NVIDIA GeForce RTX 4090, 1, 22523')
            self.assertEqual(tool.gpu()[1:],[1,22523])
            with patch.dict(tool.os.environ,{'CUDA_VISIBLE_DEVICES':'1'}),self.assertRaises(ValueError):
                tool.gpu()

    def test_private_fields_or_wrong_folder_block_import(self):
        with tempfile.TemporaryDirectory()as base:
            root=Path(base)
            for i,(name,record) in enumerate([
                    ('run01/U01.json',{'sdp':None}),('run01/U01.json',{'v':[{'candidateId':17}]}),
                    ('run01/U01.json',{'url':'https://example.invalid'}),('run01/Q01.json',{}),
                    ('run01/../U01.json',{}),('/run01/U01.json',{}),('run01/U01.txt',{}),
                    ('run02/U01.json',{}),('run01/plan.json',{'duration':float('nan')})]):
                archive=root/f'{i}.zip'
                with ZipFile(archive,'x')as z:
                    z.writestr(name,json.dumps(record))
                with self.assertRaises(ValueError):
                    tool.restore(archive,root/str(i),'U')
            self.assertFalse((root/'U01.json').exists())

    def test_material_and_manifest_fail_closed(self):
        with tempfile.TemporaryDirectory()as base:
            root=Path(base)
            (root/'manifest.json').write_text(json.dumps(dict(series=['U','Q'],files={'other':'bad'})))
            with self.assertRaises(ValueError):
                tool.prepare('U',root)
            bad=root/'wrong'
            bad.write_bytes(b'unregistered')
            with self.assertRaises(ValueError):
                tool.package(bad,bad,root/'kit.zip')
            self.assertFalse((root/'kit.zip').exists())
