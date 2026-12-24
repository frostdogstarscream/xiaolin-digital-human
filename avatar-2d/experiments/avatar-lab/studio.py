"""Loop-local rehearsal host. The only targets are isolated, fictional studio roles."""
import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
import json
from time import perf_counter
from uuid import uuid4

from lab_services import Catalogue, CharacterIndex, LAB, LabPort, TENANT, Visitor, open_store
from role_manifest import Manifest, validate_role
from role_state import Conflict, State
from scoped_dialogue import Binding, Dialogue, Policy, Rejected


@dataclass
class Slot:
    manifest: Manifest
    version: int
    book: Catalogue
    memory: object
    resources: AsyncExitStack
    sessions: dict = field(default_factory=dict)

    def revoke(self):
        for dialogue in self.sessions.values():
            dialogue.close()
        self.sessions.clear()


class Studio:
    """Prepare new resources before committing the role pointer. No shared defaults."""
    def __init__(self, root, index=None):
        self.index = index if index is not None else CharacterIndex()
        self.state = State(root, self.index.name)
        self.live = {}
        self.locks = {}
        self.closed = False
        self._finalizers = set()

    def _lock(self, role):
        self._check()
        return self.locks.setdefault(validate_role(role), asyncio.Lock())

    def _check(self):
        if self.closed:
            raise Conflict("Closed studio")

    async def boot(self, *, fixtures=True):
        self._check()
        if self.live:
            raise Conflict("Already running")
        if fixtures and not self.state.list():
            data = json.loads((LAB / "fixtures.json").read_text(encoding="utf-8"))
            for spec in data:
                await self.create(spec)
                await self.change(spec["role"], "start", 1)
        else:
            for role in self.state.list():
                row = self.state.row(role)
                if row["running"]:
                    try:
                        self.live[role] = await self._prepare(row, row["current"])
                    except Exception:
                        # Fail this role closed. Its records remain available for diagnosis.
                        self.state.point(role, row, "stop", row["current"], False)
                        self.state.record(role, row["current"], "boot", "", "unavailable")

    def _view(self, role):
        row = self.state.row(role)
        selected = self.state.preview(role, row["current"])
        staged = self.state.preview(role, row["staged"]) if row["staged"] else None
        return dict(role=role, current=row["current"], previous=row["previous"], staged=row["staged"],
                    next=staged.public() if staged else None, revision=row["revision"],
                    running=role in self.live, spec=selected.public() if selected else None,
                    digest=self.state.digest(selected)[:12] if selected else None, index=self.index.name,
                    sessions=len(self.live[role].sessions) if role in self.live else 0)

    def views(self):
        self._check()
        return [self._view(role) for role in self.state.list()]

    def _fresh(self, role, revision):
        self._check()
        row = self.state.row(role)
        if type(revision) is not int or revision != row["revision"]:
            raise Conflict("Refresh the role before changing it")
        return row

    async def create(self, data):
        spec = Manifest.parse(data)
        async with self._lock(spec.role):
            if spec.role in self.state.list():
                raise Conflict("Role already exists")
            return await self._stage(spec, None)

    async def stage(self, role, data, revision):
        spec = Manifest.parse(data)
        if role != spec.role:
            raise Rejected("forbidden")
        async with self._lock(role):
            row = self._fresh(role, revision)
            if self.state.version(role, row["current"])[0] == spec:
                raise Conflict("Unchanged manifest")
            return await self._stage(spec, revision)

    async def _stage(self, spec, revision):
        role = spec.role
        version = self.state.next_version(role)
        book = uuid4().hex
        ledger = uuid4().hex if revision is None else None
        # New database IDs are never reused, even after a failed build. An
        # interrupted write cannot overwrite a version referenced by the host.
        async with AsyncExitStack() as stack:
            sdk = await open_store(self.state.file(book), role, f"book-{version}", self.index,
                                   create=True, articles=spec.articles)
            stack.push_async_callback(sdk.close)
            await Catalogue(sdk, role, version, spec.articles).verify(spec.articles)
            if ledger:
                memory = await open_store(self.state.file(ledger), role, "memory", self.index,
                                          create=True)
                stack.push_async_callback(memory.close)
        self._check()
        self.state.insert(spec, version, book, ledger, revision)
        return self._view(role)

    async def _prepare(self, row, version):
        role = row["role"]
        spec, book = self.state.version(role, version)
        async with AsyncExitStack() as stack:
            library = await open_store(self.state.file(book), role, f"book-{version}", self.index)
            stack.push_async_callback(library.close)
            ledger = await open_store(self.state.file(row["ledger"]), role, "memory", self.index)
            stack.push_async_callback(ledger.close)
            catalogue = Catalogue(library, role, version, spec.articles)
            await catalogue.verify(spec.articles)
            return Slot(spec, version, catalogue, ledger.memory, stack.pop_all())

    async def _release(self, slot):
        if slot:
            slot.revoke()
            task = asyncio.create_task(slot.resources.aclose())
            self._finalizers.add(task)
            task.add_done_callback(self._finalizers.discard)
            await asyncio.shield(task)

    async def change(self, role, action, revision):
        async with self._lock(role):
            row = self._fresh(role, revision)
            old = self.live.get(role)
            version = row["current"]
            running = bool(row["running"])
            if action in ("activate", "rollback"):
                version = row["staged" if action == "activate" else "previous"]
                if not version:
                    raise Conflict("No eligible version")
            elif action in ("start", "stop"):
                if running == (action == "start"):
                    raise Conflict("Already in requested state")
                running = action == "start"
            else:
                raise Rejected("forbidden")
            prepared = await self._prepare(row, version) if action != "stop" else None
            try:
                self._check()
                self.state.point(role, row, action, version, running)
            except BaseException:
                await self._release(prepared)
                raise
            # No await between durable commit, pointer exchange and invalidation.
            if running:
                self.live[role] = prepared
            else:
                self.live.pop(role, None)
            await self._release(old)
            if not running:
                await self._release(prepared)
            return self._view(role)

    def connect(self, role, visitor, version):
        self._check()
        slot = self.live.get(validate_role(role))
        if (slot is None or type(version) is not int or slot.version != version or not isinstance(visitor, Visitor)
                or type(visitor.tools) is not frozenset):
            raise Rejected("forbidden")
        if len(slot.sessions) >= 24:
            raise Conflict("Session limit")
        # Running sessions keep their original, validated in-memory snapshot.
        # Don't issue another lease on a version whose stored manifest no longer agrees.
        if self.state.preview(role, version) != slot.manifest:
            raise Rejected("unavailable")
        spec = slot.manifest
        grants = {"shared_read"}
        if visitor.verified:
            if spec.memory:
                grants.update(("memory_read", "memory_write"))
            grants.update("tool:" + tool for tool, _ in spec.tools if tool in visitor.tools)
        b = Binding(TENANT, role, visitor.subject, "lab", visitor.verified,
                    frozenset(grants), slot.version)
        policy = Policy(role, spec.name, slot.version, spec.intro, spec.fay_persona,
                        spec.fay_dialogue, spec.fay_tools)
        local = LabPort(role, spec.name, spec.intro, spec.tools)
        fay = LabPort(role, spec.name, spec.intro, spec.tools)

        def current(bound, selected):
            return (not self.closed and self.live.get(role) is slot and bound is b
                    and selected is policy)

        dialogue = Dialogue(b, policy, slot.book, slot.memory, local, fay, current)
        self.state.record(role, version, "connect", dialogue.session)
        slot.sessions[dialogue.session] = dialogue
        return dialogue

    def disconnect(self, dialogue):
        dialogue.close()
        slot = self.live.get(dialogue.binding.role)
        if slot and slot.sessions.pop(dialogue.session, None) is dialogue:
            self.state.record(dialogue.binding.role, slot.version, "disconnect", dialogue.session)

    def _owned(self, dialogue):
        self._check()
        slot = self.live.get(dialogue.binding.role)
        if not slot or slot.sessions.get(dialogue.session) is not dialogue or dialogue.closed:
            raise Rejected("cancelled")

    async def ask(self, dialogue, text, *, tool=None, recall=False):
        self._owned(dialogue)
        start = perf_counter()
        status = "failed"
        try:
            reply = await dialogue.ask(text, tool=tool, recall=recall)
            self._owned(dialogue)
            status = reply.source
            return reply
        except Rejected as exc:
            status = exc.status if exc.status in {"forbidden", "timeout", "cancelled"} else "failed"
            raise
        finally:
            if not self.closed:
                self.state.record(dialogue.binding.role, dialogue.policy.revision, "ask",
                                  dialogue.session, status, round((perf_counter()-start)*1000, 3))

    def pending_reply(self, dialogue, ticket):
        self._owned(dialogue)
        reply = dialogue.pending[0] if dialogue.pending else None
        return reply if reply and reply.turn == ticket else None

    async def acknowledge(self, dialogue, ticket):
        reply = self.pending_reply(dialogue, ticket)
        if not reply:
            return "skipped"
        result = await dialogue.delivered(reply)
        self._owned(dialogue)
        self.state.record(dialogue.binding.role, dialogue.policy.revision, "delivery",
                          dialogue.session, result)
        return result

    async def close(self):
        if self.closed:
            return
        self.closed = True
        async with AsyncExitStack() as stack:
            for lock in list(self.locks.values()):
                await stack.enter_async_context(lock)
            slots = list(self.live.values())
            self.live.clear()
            try:
                await asyncio.gather(*(self._release(slot) for slot in slots))
                await asyncio.gather(*self._finalizers)
            finally:
                self.state.close()
