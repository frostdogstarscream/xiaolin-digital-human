"""Used only in an isolated, single-identity candidate. No shared audio across policies."""
import asyncio
import json
from collections import OrderedDict


async def lookup(session,turn,text):
    if session.m31=="legacy":
        return await session.gateway.router.search("knowledge",text,session.user,turn,avatar_id="peizong")
    async def query():
        rx,tx=await asyncio.open_unix_connection("/ipc/reader.sock")
        try:
            tx.write(json.dumps(text,ensure_ascii=False).encode()+b"\n")
            await tx.drain()
            result=json.loads(await rx.readline())
            if result.get("status") not in ("ok","not_requested"):
                raise RuntimeError("Knowledge unavailable")
            return result
        finally:
            tx.close()
    return await asyncio.wait_for(query(),1.0)


clips=OrderedDict()
async def audio(reply,result,synthesize):
    key=None
    if result.get("route")=="faq":
        # The database must confirm exact authorization and content on every turn.
        row=result["matches"][0]
        key=("peizong","Bellona",row["id"],row["version"],reply)
        if key in clips:
            clips.move_to_end(key)
            return clips[key],True
    pcm=await synthesize(reply,voice="Bellona")
    if key and pcm:
        clips[key]=pcm
        if len(clips)>16:
            clips.popitem(last=False)
    return pcm,False
