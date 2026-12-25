"""Ordered, bounded writer for dialogue history only. Business transactions stay synchronous."""
import asyncio
from copy import deepcopy
import logging
from pathlib import Path
import re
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


class RoleDialogueWriters:
    """One directory, queue, SQLite database and daily archive per configured role.

    Create these at gateway startup. There is no default writer, and opening a
    role never falls back to the legacy shared database.
    """

    def __init__(self, directory, roles, *, capacity=2048):
        if type(roles) not in (list, tuple) or not roles:
            raise ValueError('Invalid log roles')
        if any(not isinstance(role, str) or not re.fullmatch('[a-z][a-z0-9_-]{0,63}', role)
               for role in roles) or len(set(roles)) != len(roles):
            raise ValueError('Invalid log roles')
        base = Path(directory).resolve() / 'role-logs'
        roots = {role: base / ('role-' + role) for role in roles}
        for root in roots.values():
            # A restored tree must not alias another role's database or archive.
            for path in (root, root / 'logs', root / 'dialogue_logs.sqlite3'):
                if path.resolve() != path or (path.is_file() and path.stat().st_nlink != 1):
                    raise ValueError('Ambiguous log storage')
        self._writers = {role: DialogueWriter(root, capacity) for role, root in roots.items()}

    def for_role(self, role):
        if not isinstance(role, str) or role not in self._writers:
            raise ValueError('Unknown log role')
        return self._writers[role]

    def metrics(self):
        metrics = [w.metrics() for w in self._writers.values()]
        return {**{k: sum(m[k] for m in metrics)
                   for k in ('pending', 'errors', 'rejected', 'completed')},
                'max_ms': max(m['max_ms'] for m in metrics)}

    async def close(self):
        await asyncio.gather(*(w.close() for w in self._writers.values()))


def role_writer(log, avatar_id):
    # Isolated validation, legacy gateways and test fixtures already own a writer.
    return log.for_role(avatar_id) if isinstance(log, RoleDialogueWriters) else log


def turn_writer(log, turn):
    # Use the role captured at turn creation, even after settings have changed.
    return role_writer(log, turn.get('avatar_id') if isinstance(turn, dict) else None)
