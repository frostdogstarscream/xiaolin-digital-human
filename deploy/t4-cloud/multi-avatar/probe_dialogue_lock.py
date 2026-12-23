"""Synthetic SQLite contention probe. All writes go to temporary databases."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'avatar-2d/experiments/qwen-realtime-v2'))
import asyncio,sqlite3,threading,tempfile,time
from log_writer import DialogueWriter

async def run(use_async):
    with tempfile.TemporaryDirectory() as tmp:
        writer=DialogueWriter(Path(tmp))
        ready=threading.Event()
        def hold():
            with sqlite3.connect(writer.store.db_path) as db:
                db.execute('BEGIN IMMEDIATE')
                ready.set()
                time.sleep(.2)
            db.close()
        thread=threading.Thread(target=hold)
        thread.start()
        assert ready.wait(2)
        begin=time.perf_counter()
        (writer if use_async else writer.store).start_turn('f01')
        await asyncio.sleep(.020)
        delay=round((time.perf_counter()-begin)*1000-20,1)
        await writer.close()
        thread.join()
        assert not writer.errors and 'f01' in writer.store.export_jsonl(limit=10)
        return delay

async def main():
    for i in range(4):
        modes=[True,False] if i%2 else [False,True]
        print({('async' if m else 'sync'):await run(m) for m in modes})
if __name__ == '__main__':
    asyncio.run(main())
