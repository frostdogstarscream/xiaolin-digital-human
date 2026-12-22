"""Run on 94. Never mounts a different avatar's SQL data or publishes TCP ports."""
from pathlib import Path
import json
import os
import secrets
import socket
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parent
BASE=Path('/opt/xiaolin')
DEPS=BASE/'evaluations/knowledge-m3-01a29d0a'
PG='xiaolin-knowledge-pg'
SERVICE='xiaolin-knowledge-m31'
DATA=BASE/'shared/xiaolin-m31'


def docker(*args):
    return subprocess.check_output(['docker',*args],text=True,timeout=120).strip()


def request(ipc,op,**data):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(18)
        sock.connect(str(ipc/'knowledge.sock'))
        sock.sendall(json.dumps({'avatar':'xiaolin','op':op,**data}).encode()+b'\n')
        return json.loads(sock.makefile('rb').readline(65536))


def setup(test=False):
    os.umask(0o077)
    suffix='-test-'+secrets.token_hex(4) if test else ''
    pg,service=PG+suffix,SERVICE+suffix
    store=ROOT.parent/('m31'+suffix) if test else DATA
    if not test and (store/'installed.json').is_file():
        record=json.loads((store/'installed.json').read_text())
        for name in (pg,service):
            if docker('inspect','--format','{{.Id}}',name)!=record[name]:
                raise RuntimeError('Container identity changed')
        result=request(store/'ipc','list')
        assert result['status']=='ok'
        print('Existing M3.1',result['count'])
        return
    if store.is_symlink():
        raise ValueError('Unexpected storage link')
    store.mkdir(parents=True,exist_ok=True)
    keys=store/'keys'
    ipc=store/'ipc'
    for path in (keys,ipc,store/'db'):
        path.mkdir(mode=0o700,exist_ok=True)
    for name in ['m2_app','m2_editor','postgres']:
        path=keys/name
        if not path.exists():
            with path.open('x') as f:
                f.write(secrets.token_hex(32))
        assert not path.is_symlink() and not path.stat().st_mode & 0o077
    if not test:
        admin=BASE/'deployment/secrets/xiaolin-admin.key'
        admin.parent.mkdir(exist_ok=True,mode=0o700)
        if not admin.exists():
            with admin.open('x') as f:
                f.write(secrets.token_hex(32))
        assert not admin.is_symlink() and not admin.stat().st_mode & 0o077
    ids={}
    def mount(src,dst,mode='ro'):
        assert src.exists()
        return ['-v',str(src)+':'+dst+':'+mode]
    try:
        image=docker('inspect','--format','{{.Image}}','ak-m3-pg-01a29d0a')
        policy='no' if test else 'unless-stopped'
        pgargs=['run','-d','--pull=never','--name',pg,'--network','none','--restart',policy,
                '-e','POSTGRES_DB=xiaolin','-e','POSTGRES_PASSWORD_FILE=/secret']
        pgargs+=mount(keys/'postgres','/secret')+mount(store/'db','/var/lib/postgresql/data','rw')
        ids[pg]=docker(*pgargs,image,'postgres','-c','listen_addresses=127.0.0.1')
        for _ in range(50):
            if subprocess.run(['docker','exec',ids[pg],'pg_isready','-q','-h','127.0.0.1','-d','xiaolin','-U','postgres']).returncode==0:
                break
            time.sleep(.5)
        else:raise RuntimeError('DB unavailable')
        args=['--pull=never','--network','container:'+pg,'--read-only','--cap-drop','ALL',
              '--security-opt','no-new-privileges','--cpus','3','--memory','5g','--tmpfs','/tmp',
              '-e','PYTHONPATH=/deps:/app/src','-e','OPENBLAS_NUM_THREADS=1','-e','TOKENIZERS_PARALLELISM=false']
        args+=mount(ROOT,'/app')+mount(DEPS/'lib','/deps')+mount(DEPS/'output/knowledge-m3-local/models','/models')
        # Only the one-shot initializer gets the database owner key.
        run=['python:3.12-slim-bookworm','python','-B','/app/xiaolin_m31.py']
        docker('run','--rm',*args,*mount(keys,'/keys'),*run,'--bootstrap')
        for role in ('m2_app','m2_editor'):
            args+=mount(keys/role,'/keys/'+role)
        ids[service]=docker('run','-d','--name',service,'--restart',policy,*args,*mount(ipc,'/ipc','rw'),*run)
        for _ in range(80):
            if (ipc/'knowledge.sock').is_socket():
                break
            time.sleep(.5)
        result=request(ipc,'list')
        assert result['count']==0 and result['backend']=='m3.1'
        if test:
            item=request(ipc,'add',title='回归材料',content='蓝枫展厅的导览台在五楼北侧。')
            assert item['status']=='ok',item['status']
            hit=request(ipc,'search',query='蓝枫展厅的导览台在哪里？')
            assert hit['route']=='hybrid' and '五楼' in hit['matches'][0]['content']
            assert request(ipc,'search',query='导览台',avatar='peizong')['status']=='forbidden'
            assert request(ipc,'remove',id=item['id'])['status']=='ok'
            assert not request(ipc,'search',query='蓝枫展厅的导览台在哪里？')['matches']
            print('ISOLATED_M31_OK hybrid add/search/revoke/cross-avatar')
        else:
            (store/'installed.json').write_text(json.dumps(ids))
            print('XIAOLIN_M31_READY',result['count'])
    finally:
        if test:
            for cid in reversed(list(ids.values())):
                docker('stop','-t','8',cid)
                docker('rm',cid)


if __name__=='__main__':
    setup(test='--test' in sys.argv)
