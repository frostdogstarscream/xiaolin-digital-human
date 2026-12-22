"""Dedicated Xiaolin M3.1 service. Only a private Unix socket, no cloud fallback."""
import asyncio
import hashlib
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

import asyncpg
from ai_knowledge.adapters.onnx_local import LocalModel, BGE, CROSS
from ai_knowledge.adapters.postgres import PostgresKnowledge
from ai_knowledge.contracts import RequestContext
from ai_knowledge.hybrid import HybridSearch, terms
from ai_knowledge.integrations.fay import FayReadAdapter

TENANT = 'xiaolin-independent'
ROOT = Path(__file__).parent
SOCKET = Path('/ipc/knowledge.sock')
SPACE = 'business'


def options(user):
    return dict(host='127.0.0.1', database='xiaolin', user=user,
                password=Path('/keys',user).read_text().strip(), ssl=False,
                server_settings={'jit':'off'}, timeout=5, command_timeout=10)


def context(edit=False):
    token = uuid.uuid4().hex
    return RequestContext(TENANT,'xiaolin','publisher' if edit else 'display','kiosk',
        token,token,token,'manager' if edit else 'visitor',
        frozenset({'knowledge_manage'} if edit else {'shared_read'}),
        time.monotonic()+10,turn_id=token,policy_version=1,mode='fay_reader')


async def bootstrap(space):
    db=await asyncpg.connect(**options('postgres'))
    try:
        scripts=[(ROOT/'migrations'/n).read_text() for n in
                 ('002_postgres.sql','002b_membership.sql','003_search.sql')]
        stamp=hashlib.sha256(''.join(scripts).encode()).hexdigest()
        async with db.transaction():
            await db.execute("SELECT pg_advisory_xact_lock(712031)")
            if await db.fetchval("SELECT to_regclass('public.xiaolin_schema') IS NOT NULL"):
                if await db.fetchval("SELECT digest FROM public.xiaolin_schema") != stamp:
                    raise RuntimeError('Unexpected migration revision')
                return
            await db.execute("""REVOKE CREATE ON SCHEMA public FROM PUBLIC;
              CREATE EXTENSION vector;
              CREATE ROLE m2_owner NOLOGIN NOSUPERUSER NOBYPASSRLS;
              GRANT CREATE ON DATABASE xiaolin TO m2_owner;
              CREATE TABLE public.xiaolin_schema(digest text NOT NULL)""")
            for role in ('m2_app','m2_editor'):
                secret=options(role)['password']
                if not re.fullmatch('[0-9a-f]{64}',secret):
                    raise ValueError('Invalid role secret')
                await db.execute(f"CREATE ROLE {role} LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS PASSWORD '{secret}'")
            await db.execute('SET LOCAL ROLE m2_owner')
            for script in scripts:
                await db.execute(script)
            await db.execute("""GRANT INSERT ON ak.lexeme TO m2_editor;
              CREATE POLICY insert_terms ON ak.lexeme FOR INSERT TO m2_editor
              WITH CHECK (tenant=ak.ctx('tenant') AND base IN (SELECT ak.allowed_bases(true)));
              RESET ROLE;
              REVOKE CREATE ON DATABASE xiaolin FROM m2_owner""")
            await db.execute('INSERT INTO public.xiaolin_schema VALUES ($1)',stamp)
            await db.execute('INSERT INTO ak.tenant VALUES($1)',TENANT)
            await db.execute("INSERT INTO ak.avatar VALUES($1,'xiaolin')",TENANT)
            await db.execute('INSERT INTO ak.profile VALUES($1,$2,$3,$4,$5,$6,$7,$8)',TENANT,*vars(space).values())
            await db.execute('INSERT INTO ak.base VALUES($1,$2)',TENANT,SPACE)
            await db.execute("INSERT INTO ak.binding VALUES($1,$2,'xiaolin')",TENANT,SPACE)
            for user,kind,grant in [('display','visitor','shared_read'),('publisher','manager','manage')]:
                await db.execute("INSERT INTO ak.subject VALUES($1,$2,'kiosk',$3)",TENANT,user,kind)
                await db.execute("INSERT INTO ak.avatar_access VALUES($1,'xiaolin',$2,'kiosk')",TENANT,user)
                await db.execute("INSERT INTO ak.permission VALUES($1,$2,$3,'kiosk',$4)",TENANT,SPACE,user,grant)
    finally:
        await db.close()


class Library:
    def __init__(self,reader,editor,encoder,ranker):
        self.reader,self.editor,self.encoder=reader,editor,encoder
        self.search=FayReadAdapter(HybridSearch(reader,encoder,ranker,rank_timeout=.19),rerank=True)
        self.lock=asyncio.Lock()

    async def change(self,request):
        adding=request['op']=='add'
        title=str(request.get('title') or '').strip()
        body=str(request.get('content') or '').strip()
        key=uuid.uuid4().hex if adding else request.get('id','')
        if not re.fullmatch('[0-9a-f]{32}',key) or (adding and not (1<=len(title)<=120 and 1<=len(body)<=4000)):
            raise ValueError('Invalid document')
        async with self.lock:
            if adding:
                vector=await asyncio.to_thread(self.encoder.embed,title+'\n'+body,query=False)
            version=uuid.uuid4().hex
            async with self.editor.transaction(context(True),write=True) as db:
                await db.execute('SELECT pg_advisory_xact_lock(712032)')
                current=await db.fetchval('SELECT current_release FROM ak.base WHERE tenant=$1 AND base=$2',TENANT,SPACE)
                if not adding and not await db.fetchval('SELECT 1 FROM ak.release_entry WHERE tenant=$1 AND base=$2 AND release=$3 AND document=$4',TENANT,SPACE,current,key):
                    return dict(status='missing')
                sp=self.encoder.space
                await db.execute('INSERT INTO ak.release(tenant,base,release,profile) VALUES($1,$2,$3,$4)',TENANT,SPACE,version,sp.profile)
                if current:
                    await db.execute("""INSERT INTO ak.release_entry SELECT tenant,base,$3,document,version
                        FROM ak.release_entry WHERE tenant=$1 AND base=$2 AND release=$4 AND document<>$5""",
                        TENANT,SPACE,version,current,key)
                if adding:
                    await db.execute("INSERT INTO ak.document VALUES($1,$2,$3,'xiaolin-admin')",TENANT,SPACE,key)
                    await db.execute('INSERT INTO ak.document_version VALUES($1,$2,$3,$4,$5,$6)',TENANT,SPACE,key,version,title,time.time())
                    await db.execute('INSERT INTO ak.release_entry VALUES($1,$2,$3,$4,$3)',TENANT,SPACE,version,key)
                    await db.execute('INSERT INTO ak.chunk VALUES($1,$2,$3,$3,$4,0,$5,NULL)',TENANT,SPACE,key,version,body)
                    await db.execute('INSERT INTO ak.embedding VALUES($1,$2,$3,$4,$5,$6::text::vector)',
                                     TENANT,SPACE,key,sp.profile,sp.dimensions,json.dumps(vector))
                    await db.execute("""INSERT INTO ak.lexeme VALUES($1,$2,$3,
                        setweight(to_tsvector('simple',$4),'A') || setweight(to_tsvector('simple',$5),'D'))""",
                        TENANT,SPACE,key,' '.join(terms(title)),' '.join(terms(body)))
                await db.execute('SELECT ak.publish($1,$2)',SPACE,version)
            return dict(status='ok',id=key)

    async def handle(self,request):
        if request.get('avatar')!='xiaolin':
            return dict(status='forbidden')
        op=request['op']
        if op in ('add','remove'):
            return await self.change(request)
        if op=='list':
            async with self.reader.transaction(context()) as db:
                rows=await db.fetch('SELECT document AS id,title,original_at AS created FROM ak.document_version ORDER BY original_at DESC LIMIT 500')
                return dict(status='ok',backend='m3.1',documents=[dict(r) for r in rows],
                            count=await db.fetchval('SELECT count(*) FROM ak.document_version'))
        if op!='search' or not isinstance(request.get('query'),str) or not 0<len(request['query'])<=500:
            raise ValueError('Invalid operation')
        result=await self.search.lookup(context(),request['query'])
        return dict(status=result.status,route=result.coverage.get('route','none'),
                    matches=[dict(id=e.chunk_id,title=e.title,content=e.content,source=e.source,
                                  score=e.score,version=e.version) for e in result.evidence[:3]] if result.status=='ok' else [])


async def main():
    encoder=LocalModel(Path('/models'),BGE)
    if '--bootstrap' in sys.argv:
        return await bootstrap(encoder.space)
    reader=await PostgresKnowledge.connect(**options('m2_app'))
    editor=await PostgresKnowledge.connect(max_size=1,**options('m2_editor'))
    lib=Library(reader,editor,encoder,LocalModel(Path('/models'),CROSS))
    async def serve(rx,tx):
        try:
            try:
                req=json.loads(await asyncio.wait_for(rx.readline(),2))
                result=await asyncio.wait_for(lib.handle(req),12)
            except Exception as exc:
                print('M31',type(exc).__name__,flush=True)
                result={'status':'unavailable'}
            tx.write(json.dumps(result,ensure_ascii=False).encode()+b'\n')
            await tx.drain()
        finally:
            tx.close()
    os.umask(0o077)
    if SOCKET.is_socket():
        SOCKET.unlink()
    async with await asyncio.start_unix_server(serve,path=str(SOCKET)) as server:
        await server.serve_forever()


if __name__=='__main__':
    asyncio.run(main())
