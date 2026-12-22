import asyncio
from .contracts import CapabilitySnapshot, Rejected
from .retrieval import retrieve, validate_vector


class KnowledgeService:
    def __init__(self, sdk):
        self.sdk = sdk
        self._imports = asyncio.Semaphore(1)

    async def get_capabilities(self, ctx):
        try:
            async with self.sdk.operation(ctx):
                return await self.sdk.store.probe(ctx)
        except Rejected as exc:
            if exc.status != 'timeout':
                raise
        except Exception:
            pass
        return CapabilitySnapshot("unknown", "unknown", False, -1)

    async def search(self, ctx, query):
        return await retrieve(self.sdk, "knowledge", ctx, query)

    async def summary(self, ctx):
        async with self.sdk.operation(ctx):
            return await self.sdk.store.summary(ctx)

    async def add_text(self, ctx, title, content):
        async with self.sdk.operation(ctx), self._imports:
            ctx.check("knowledge_manage")
            if not isinstance(title,str) or not title.strip() or len(title)>100:
                raise ValueError("标题需为1–100字")
            if not isinstance(content,str) or not 1 <= len(content.strip()) <= 12000:
                raise ValueError("正文需为1–12000字")
            chunks = [content[i:i+700] for i in range(0,len(content),650)]
            items = []
            for i, text in enumerate(chunks,1):
                ctx.check()
                model, vector = await self.sdk.models.embed(text)
                validate_vector(vector)
                items.append((title if len(chunks)==1 else f"{title} · {i}",text,model,vector))
            ctx.check()
            return await self.sdk.store.insert_chunks(ctx,items)

    async def delete_chunk(self, ctx, identifier):
        async with self.sdk.operation(ctx):
            return await self.sdk.store.delete_owned_or_managed(ctx, identifier)
