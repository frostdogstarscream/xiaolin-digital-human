"""Run with the optional local M3 dependencies and an existing model directory."""
import asyncio
from contextlib import AsyncExitStack
from pathlib import Path
import sys
import tempfile
from time import perf_counter

from lab_services import BgeIndex, LabPort, TENANT, Catalogue, open_store
from scoped_dialogue import Binding, Policy, Dialogue


async def check(index, root, role, name, mark, fay):
    facts = (("今天的开放时间", f"星图馆于{mark}开门，欢迎来访。"),
             ("路线", f"从{name}栈道进入星图馆。"), ("颜色", f"展品标牌使用{name}色。"))
    async with AsyncExitStack() as stack:
        book = await open_store(root/(role+"-k"), role, "library", index, create=True, articles=facts)
        stack.push_async_callback(book.close)
        db = await open_store(root/(role+"-m"), role, "memory", index, create=True)
        stack.push_async_callback(db.close)
        policy = Policy(role, name, 1, "虚构讲解员", fay_dialogue=fay)

        def connect(who):
            grants = frozenset({"shared_read", "memory_read", "memory_write"})
            user = Binding(TENANT, role, who, "e", True, grants, 1)
            return Dialogue(user, policy, Catalogue(book, role, 1, facts), db.memory,
                            LabPort(role, name, "", {}), LabPort(role, name, "", {}),
                            lambda *_: True)

        session = connect("violet")
        reply = await session.ask("今天的开放时间？")
        saved = await session.delivered(reply)
        assert mark in reply.text and reply.source == "faq" and saved == "saved"
        memory = await session.ask("开门", recall=True)
        assert mark in memory.text
        other = await connect("indigo").ask("开门", recall=True)
        assert not other.references
        values = []
        for _ in range(3):
            result = await session.ask("星图馆几点开门？")
            assert mark in result.text and result.references
            values.append(result.elapsed_ms)
        print(role, reply.speaker, reply.elapsed_ms, memory.elapsed_ms, values)


async def main(path):
    start = perf_counter()
    index = BgeIndex(path)
    print("loaded", index.name, index.rank.revision[:12], round((perf_counter() - start)*1000))
    with tempfile.TemporaryDirectory() as temp:
        await asyncio.gather(check(index, Path(temp), "studio-amber", "琥珀", "上午九点", False),
                             check(index, Path(temp), "studio-cyan", "青蓝", "下午三点", True))


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
