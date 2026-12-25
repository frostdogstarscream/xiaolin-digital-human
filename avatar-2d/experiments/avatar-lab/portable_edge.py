"""Verify an existing offline Windows package using Node Playwright in a private directory."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from portable_rehearsal import Portable,ready


async def verify(exe,state):
    env=os.environ.copy()
    modules=Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules'
    if (modules/'playwright').is_dir():
        env['NODE_PATH']=str(modules)
    binary=shutil.which('node')
    if not binary:
        raise RuntimeError('Node unavailable')
    app=Portable(exe,state)
    job=None
    try:
        url=await app.start()
        job=await asyncio.create_subprocess_exec(binary,Path(__file__).with_suffix('.cjs'),env=env,
            cwd=state.parent,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW)
        data,err=await asyncio.wait_for(job.communicate(url.encode('ascii')),timeout=115)
        report=json.loads(data)
        if (job.returncode or report.get('stage')!='done' or err):
            print('rehearsal',json.dumps(report),job.returncode,len(err),flush=True)
            raise RuntimeError('Browser rehearsal failed')
        roles={item["role"]:item for item in app.views()}
        if (set(roles)!={'studio-amber','studio-cyan','studio-iris'}
              or roles['studio-amber']['running'] or not roles['studio-cyan']['running']
              or not roles['studio-iris']['running'] or roles['studio-amber']['current']!=1):
            raise RuntimeError('Unexpected final role status')
        for _ in range(50):
            if not any(r['sessions'] for r in app.views()):
                break
            await asyncio.sleep(.04)
        else:
            raise RuntimeError('Lingering session')
        report.update(roles=3,running=2,old_revision_restored=True,remaining_sessions=0)
    finally:
        if job and job.returncode is None:
            job.terminate()
            await job.wait()
        await app.close()
    return dict(report,exit=app.proc.returncode)


def run(archive,digest):
    if os.name!='nt' or not __debug__:
        raise RuntimeError('Windows required')
    with tempfile.TemporaryDirectory(prefix='离线浏览器复核 ') as folder:
        root=Path(folder).resolve()
        binary=ready(archive,digest,root)
        result=asyncio.run(verify(binary,root/'测试数据'))
    if root.exists():
        raise RuntimeError('Temporary profile still exists')
    print('verified',json.dumps(dict(result,archive=digest,cleaned=True)),flush=True)


if __name__=='__main__':
    if len(sys.argv)!=3:
        raise SystemExit('portable_edge.py <kit.zip> <trusted sha256>')
    run(Path(sys.argv[1]),sys.argv[2])
