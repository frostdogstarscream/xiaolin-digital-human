"""Allow-list only. The private bundle contains the ten authorized business records."""
import asyncio
import io
import json
import tarfile
from hashlib import sha256
from m3_lab import ROOT, PostgresKnowledge, options, source


async def build():
    module = ROOT.parents[1]/"ai-knowledge"
    reader = await PostgresKnowledge.connect(**options("m2_app"))
    try:
        rows = await source(reader)
    finally:
        await reader.close()
    target = ROOT/"evaluation.tar.gz"
    with tarfile.open(target,"w:gz") as tf:
        for pattern in ("src/ai_knowledge/**/*.py","migrations/*.sql","benchmarks/m3_qa.py",
                        "tools/m2_db.py","tools/m2_local.py","tools/m2_import.py",
                        "tools/m3_lab.py","tools/m3_server.py","tools/m3_console.py",
                        "benchmarks/m3_server_media.py"):
            for path in module.glob(pattern):
                if path.is_symlink():
                    raise ValueError("Unexpected link")
                tf.add(path,"ai-knowledge/"+path.relative_to(module).as_posix())
        data = json.dumps(rows,ensure_ascii=False).encode()
        info = tarfile.TarInfo("records.json")
        info.size,info.mode = len(data),0o600
        tf.addfile(info,io.BytesIO(data))
    print(sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    asyncio.run(build())
