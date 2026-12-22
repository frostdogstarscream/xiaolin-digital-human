"""Populate isolated capabilities_peizong.sqlite3 with the 10-document Yang Peipei Studio KB using Pro/BAAI/bge-m3 and verify 6-query RAG + Rerank recall."""
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, "/formal/avatar-2d/experiments/qwen-realtime-v2")

import aiohttp
from capabilities import DEFAULT_ADMIN_USER, Router, Settings


QUERIES = [
    ("示例馆样本QU08", "示例主题01"),
    ("示例馆样本QU11", "示例主题02"),
    ("示例馆样本QU14", ("示例主题03", "示例主题04")),
    ("示例馆样本QU17", ("示例主题05", "示例主题06")),
    ("示例馆样本QU20", "示例主题07"),
    ("示例馆样本QU23", ("示例主题08", "示例主题09")),
]


async def main():
    docs = json.loads(Path("/peizong/demo_role_a_studio_kb_20260901.json").read_text(encoding="utf-8"))
    assert len(docs) == 10, len(docs)

    settings = Settings(Path("/formal/state"))
    async with aiohttp.ClientSession(trust_env=False) as http:
        router = Router(settings, http)
        pz_store = router.store_for("peizong")
        with pz_store.db() as db:
            db.execute("DELETE FROM documents WHERE kind='knowledge'")
        xl_before = len(router.store_for("xiaolin").rows("knowledge", DEFAULT_ADMIN_USER))

        for item in docs:
            ids = await router.add_knowledge(DEFAULT_ADMIN_USER, item["title"], item["content"], avatar_id="peizong")
            print(f"INGESTED [{len(ids)} chunk]: {item['title']}", flush=True)

        rows = pz_store.rows("knowledge", DEFAULT_ADMIN_USER)
        xl_after = len(router.store_for("xiaolin").rows("knowledge", DEFAULT_ADMIN_USER))
        assert len(rows) == 10, f"Expected 10 docs, got {len(rows)}"
        assert xl_before == xl_after, f"Xiaolin KB mutated! {xl_before} -> {xl_after}"
        print(f"PEIZONG_KB_COUNT={len(rows)} XIAOLIN_KB_UNCHANGED={xl_after}", flush=True)

        # Verify 6-query RAG + Rerank accuracy
        turn = {"id": "kb_verify_" + str(os.getpid()), "revision": settings.value["revision"], "cancelled": False, "avatar_id": "peizong"}
        hits = 0
        for q, expected in QUERIES:
            res = await router.search("knowledge", q, DEFAULT_ADMIN_USER, turn, avatar_id="peizong")
            assert res["status"] == "ok" and res["matches"], (q, res)
            titles = [m["title"] for m in res["matches"]]
            exp_set = (expected,) if isinstance(expected, str) else expected
            matched = any(t in exp_set for t in titles)
            assert matched, f"Missed {expected} for query {q}: got {titles}"
            hits += 1
            print(f"RAG_CHECK [{hits}/6] PASS: {q[:26]}... -> top1={titles[0]} (score={res['matches'][0]['score']:.3f})", flush=True)

        print("PEIZONG_KB_INGEST_AND_6_QUERY_VERIFY_PASSED", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
