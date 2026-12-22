import asyncio
from .contracts import Rejected
from .retrieval import retrieve, validate_vector


class MemoryService:
    def __init__(self, sdk):
        self.sdk = sdk
        self._writes = asyncio.Semaphore(2)

    async def recall(self, ctx, query):
        return await retrieve(self.sdk, "memory", ctx, query)

    async def remember_completed(self, ctx, event):
        if (not event.completed or event.welcome or event.leaked or ctx.validation
                or not event.text.strip() or not event.answer.strip()):
            return "skipped"
        try:
            async with self.sdk.operation(ctx), self._writes:
                ctx.check("memory_write", turn=True)
                content = f"用户：{event.text}\n{event.avatar_name}：{event.answer.strip()}"[:1800]
                model, vector = await self.sdk.models.embed(content)
                validate_vector(vector)
                ctx.check()
                saved = await self.sdk.store.insert_memory_once(ctx, ("已完成问答",content,model,vector))
            if not saved:
                return "duplicate"
            await self.sdk.log(ctx, "memory_saved", model=model)
            return "saved"
        except Rejected as exc:
            return exc.status
        except TimeoutError:
            return "timeout"
        except Exception:
            ctx.metric("memory_write_failed", 1)
            return "unavailable"
