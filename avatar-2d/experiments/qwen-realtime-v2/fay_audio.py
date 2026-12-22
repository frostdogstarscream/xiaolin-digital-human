"""One ordered mailbox per Fay request. No ownership inference from arrival time."""
import asyncio
from collections import Counter


class FayAudioInbox:
    def __init__(self, turn_id, context, metrics=None, limit=64):
        self.turn_id = turn_id
        self.context = {k:context[k] for k in ('controller_id','turn_id','epoch')}
        self.metrics = metrics if metrics is not None else Counter()
        self.limit = limit
        self.pending = {}
        self.cid = self.next = self.last = self.failure = None
        self.closed = False
        self.changed = asyncio.Event()

    def close(self):
        self.closed = True
        self.pending.clear()
        self.changed.set()

    def fail(self, reason):
        self.metrics[reason] += 1
        self.failure = reason
        self.changed.set()

    def accept(self, data):
        if self.closed or self.failure:
            return
        cid = data.get('CONV_ID')
        action = data.get('Action')
        payload = bool(data.get('Value') or data.get('HttpValue'))
        end = data.get('IsEnd') in (True, 1)
        seq = data.get('CONV_MSG_NO')
        if isinstance(seq,str) and seq.isascii() and seq.isdigit() and len(seq)<10:
            seq = int(seq)
        if not isinstance(cid,str) or not cid or type(seq) is not int or seq<0 or not (payload or end):
            self.metrics['invalid'] += 1
            return
        # Fay echoes ActionController.context independently of the gateway turn UUID.
        # Only that echo can establish the native conversation. Bare end markers
        # are accepted only after binding and only for the bound conversation.
        if self.cid is None or action is not None:
            if (not isinstance(action,dict) or action.get('conversation_id')!=cid
                    or any(action.get(k)!=v for k,v in self.context.items())):
                self.metrics['unbound'] += 1
                return
        if self.cid is not None and cid!=self.cid:
            self.metrics['stale'] += 1
            return
        if data.get('EmptyTurn') is True:
            # Explicitly identified native no-audio completion. Never infer this
            # from an ordinary end marker, which can precede the last payload.
            if self.cid is not None or not end or payload or seq != 0:
                self.metrics['invalid'] += 1
                return
            self.next = 1
        self.cid = cid
        if end:
            if self.last is not None and seq!=self.last:
                self.fail('conflicting_end')
                return
            self.last = seq
            self.changed.set()
        if not payload:
            return
        if self.last is not None and seq>self.last:
            self.metrics['after_end'] += 1
            return
        if seq in self.pending or (self.next is not None and seq<self.next):
            self.metrics['duplicate'] += 1
            return
        if self.next is None and (seq==0 or data.get('IsFirst') in (True,1)):
            self.next = seq
        # Reserve the terminal payload separately even if the data window is full.
        buffered = len(self.pending) - int(self.last in self.pending)
        if seq != self.last and buffered >= self.limit:
            self.fail('overflow')
            return
        self.pending[seq] = dict(turn_id=self.turn_id,value=str(data.get('Value') or ''),
            http_value=str(data.get('HttpValue') or ''),text=str(data.get('Text') or ''),
            action=action,seq=seq)
        self.changed.set()

    async def get(self):
        while True:
            if self.closed:
                raise asyncio.CancelledError
            if self.failure:
                raise RuntimeError('Fay audio '+self.failure)
            if self.next is not None and self.last is not None and self.next>self.last:
                return None
            if self.next in self.pending:
                item = self.pending.pop(self.next)
                self.next += 1
                return item
            self.changed.clear()
            await self.changed.wait()
