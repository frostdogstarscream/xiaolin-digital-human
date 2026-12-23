"""Paired retrieval only. Run inside the M3.1 gateway after voice trials."""
import asyncio
import json
import sqlite3
import sys
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
import aiohttp

base=Path('/formal')
sys.path.insert(0,str(base/'avatar-2d/experiments/qwen-realtime-v2'))
from capabilities import Settings, Router
from m31_runtime import lookup


async def compare(tmp):
    source=base/'state/capabilities_peizong.sqlite3'
    clips=json.loads((base/'m31/clips.json').read_bytes())
    with sqlite3.connect(source.as_uri()+'?mode=ro',uri=True) as db, sqlite3.connect(tmp/source.name) as copy:
        rows=db.execute("select distinct user from documents where kind='knowledge'").fetchall()
        assert len(rows)==1
        assert db.execute("select count(*) from documents").fetchone()[0]==10
        db.backup(copy)
    cfg=Settings(tmp)
    cfg.value.update(avatar_id="peizong",memory_enabled=False,knowledge_enabled=True)
    async with aiohttp.ClientSession() as http:
        gateway=SimpleNamespace(router=Router(cfg,http))
        session=SimpleNamespace(gateway=gateway,user=rows[0][0])
        for i,n in enumerate([1,2,3,4,5,6,7,9,11,14]):
            for arm in (["legacy","m3"] if i%2==0 else ["m3","legacy"]):
                session.m31=arm
                turn=dict(id=uuid.uuid4().hex,revision=cfg.value["revision"],avatar_id="peizong")
                text=clips[n]["question"]+"？"
                start=time.monotonic()
                try:
                    response=await lookup(session,turn,text)
                    print(json.dumps(dict(num=n,arm=arm,ms=round((time.monotonic()-start)*1000,2),
                        status=response.get('status'),hits=len(response.get('matches',[])),
                        route=response.get('route',arm),cache=response.get("cache",False),
                        rank=response.get("rank"))),flush=True)
                except Exception as exc:
                    print(json.dumps(dict(num=n,arm=arm,error=type(exc).__name__)),flush=True)
                    return


if __name__=="__main__":
    assert (base/'m31/round4.exit').read_text().strip()=="0"
    with tempfile.TemporaryDirectory(prefix="m31-") as tmp:
        asyncio.run(compare(Path(tmp)))
