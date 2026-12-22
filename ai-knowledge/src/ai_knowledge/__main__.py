"""Offline smoke test with a new, disposable database and deterministic vectors."""
import asyncio
import json
import tempfile
from pathlib import Path
from time import monotonic

from . import CompletedTurn, KnowledgeSDK, RequestContext
from .adapters.sqlite import initialize_empty


class FixtureModels:
    async def embed(self, text, row_models=None):
        return "fixture", [1., 0.]

    async def rerank(self, query, docs, ctx):
        return "fixture", [{"index":0, "relevance_score":1.}]


async def main():
    with tempfile.TemporaryDirectory() as root:
        path = Path(root)/"sample.db"
        initialize_empty(path)
        sdk = KnowledgeSDK.sqlite(tenant="sample", paths={"avatar":path}, shared_user="admin:default",
                                  models=FixtureModels())
        ctx = RequestContext("sample","avatar","tester","scope","s","r","trace","verified",
                             frozenset({"knowledge_read","knowledge_manage","memory_write","memory_read"}),
                             monotonic()+10, turn_id="1")
        try:
            ids = await sdk.knowledge.add_text(ctx,"sample","demo")
            docs = await sdk.knowledge.search(ctx,"demo")
            saved = await sdk.memory.remember_completed(ctx,CompletedTurn("hello","world","demo",True))
            memories = await sdk.memory.recall(ctx,"hello")
            if ([e.chunk_id for e in docs.evidence] != ids or saved != "saved"
                    or len(memories.evidence) != 1 or memories.status != "ok"):
                raise RuntimeError("Offline test failed")
            print(json.dumps(dict(knowledge=docs.status, write=saved, memory=memories.status)))
        finally:
            await sdk.close()


if __name__ == "__main__":
    asyncio.run(main())
