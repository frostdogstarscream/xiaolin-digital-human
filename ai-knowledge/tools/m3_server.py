"""Run only in the network-isolated evaluation container. No production settings."""
import asyncio
import json
from pathlib import Path
from m2_db import init
from m3_lab import (admin,options,PostgresKnowledge,ROOT,LocalModel,ordered,
                    provision,migrate,BGE,E5,CROSS)
from m3_qa import measure


async def run():
    if Path.cwd()!=Path("/lab") or not Path("/.dockerenv").is_file():
        raise RuntimeError("Evaluation container required")
    rows = ordered(json.loads(Path("records.json").read_bytes()))
    await init()
    db = await admin()
    reader = await PostgresKnowledge.connect(**options("m2_app"))
    editor = await PostgresKnowledge.connect(**options("m2_editor"))
    try:
        await migrate(db)
        import sys
        model = LocalModel(ROOT/"models", E5 if "e5" in sys.argv else BGE)
        tenant = await provision(db,editor,rows,model)
        ranker = LocalModel(ROOT/"models", CROSS)
        result = await measure(reader,rows,model,tenant,ranker)
        result["database"] = await db.fetchval("SHOW server_version")
        result["vector"] = await db.fetchval("SELECT extversion FROM pg_extension WHERE extname='vector'")
        result["rls"] = await db.fetchval("SELECT count(*) FROM pg_tables WHERE schemaname='ak' AND rowsecurity")
        result["rows"] = await db.fetchval("SELECT count(*) FROM ak.chunk WHERE tenant=$1",tenant)
        result["tenant"] = tenant
        Path("/results/metrics.json").write_text(json.dumps(result,ensure_ascii=False,indent=2))
        print("M3",result["rows"],result["hybrid"]["top5"],result["blocked"])
    finally:
        await editor.close()
        await reader.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(run())
