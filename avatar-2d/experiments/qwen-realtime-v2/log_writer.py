"""Ordered, bounded writer for dialogue history only. Business transactions stay synchronous."""
import asyncio
from copy import deepcopy
import logging
import time

from dialogue_logger import DialogueLogger


class DialogueWriter:
    def __init__(self, directory, capacity=2048):
        self.store = DialogueLogger(directory)
        self.store.raise_write_errors = True
        self.queue = asyncio.Queue(maxsize=capacity)
        self.closed = False
        self.rejected = self.errors = self.completed = 0
        self.max_ms = 0
        self.worker = None
        self.writing = False

    def _start(self):
        if self.worker is None:
            self.worker = asyncio.create_task(self._consume())

    def _write(self, op, args, values):
        if self.closed or self.queue.full():
            self.rejected += 1
            if self.rejected in (1,10,100) or self.rejected % 1000 == 0:
                logging.getLogger('qwen').warning('Dialogue queue rejected %s writes',self.rejected)
            return False
        self._start()
        fields = dict(values)
        exc = fields.pop('exc',None)
        fields = deepcopy(fields)
        if exc is not None:
            fields['exc'] = exc
        self.queue.put_nowait((op,deepcopy(args),fields,None))
        return True

    def start_turn(self,*args,**kwargs):
        return self._write('start_turn',args,kwargs)

    def update_turn(self,*args,**kwargs):
        return self._write('update_turn',args,kwargs)

    def log_event(self,*args,**kwargs):
        return self._write('log_event',args,kwargs)

    async def admin(self, op, **kwargs):
        if op not in ('query','export_jsonl','clear') or self.closed:
            raise RuntimeError('Invalid or closed log operation')
        self._start()
        result = asyncio.get_running_loop().create_future()
        await self.queue.put((op,(),kwargs,result))
        return await result

    async def _consume(self):
        while True:
            entry = await self.queue.get()
            try:
                if entry is None:
                    return
                self.writing = True
                op,args,kwargs,result = entry
                started = time.monotonic()
                try:
                    value = await asyncio.to_thread(getattr(self.store,op),*args,**kwargs)
                    self.completed += 1
                    if result is not None and not result.done():
                        result.set_result(value)
                except Exception as error:
                    self.errors += 1
                    logging.getLogger('qwen').warning('Dialogue %s failed (%s)',op,type(error).__name__)
                    if result is not None and not result.done():
                        result.set_exception(RuntimeError('Dialogue operation failed'))
                self.max_ms = max(self.max_ms,round((time.monotonic()-started)*1000,2))
            finally:
                self.writing = False
                self.queue.task_done()
                entry = args = kwargs = result = value = None

    def metrics(self):
        return dict(pending=self.queue.qsize()+int(self.writing),errors=self.errors,rejected=self.rejected,
                    completed=self.completed,max_ms=self.max_ms)

    async def close(self):
        if not self.closed:
            self.closed = True
            if self.worker:
                await self.queue.put(None)
        if self.worker:
            await asyncio.shield(self.worker)
