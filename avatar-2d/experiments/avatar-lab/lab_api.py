"""Local control surface for fictional roles. The browser cannot supply identity or grants."""
import asyncio
from dataclasses import dataclass, field
from hashlib import sha256
import json
import math
from pathlib import Path
import secrets
import sys
import tempfile
import time

from rehearsal import gates, rehearse
from role_manifest import TOOLS, label, validate_role
from studio import Conflict, LAB, Rejected, Visitor

# These visitors have meaning only in the studio. None of them is an account.
VISITORS = {
    "host": Visitor("host", True, frozenset(TOOLS)),
    "guest": Visitor("guest", True, frozenset({"guide"})),
    "kiosk": Visitor("kiosk", False),
}
POSE = "8165c15558c3b3a7075ec204e3fb9bf72cc0a61c91b4f55bfff54afa91be2066"
MAX_ROLES = 12
LEASE_SECONDS = 20 * 60


def pose_data(path=None):
    """Only a pinned read-only local sample may drive the built-in puppet."""
    path = path or ((LAB if getattr(sys, "frozen", False) else LAB.parents[2] / "docs")
                    / "avatar-lab-pose.json")
    data = Path(path).read_text(encoding="utf-8")
    if sha256(data.encode()).hexdigest() != POSE:
        raise ValueError("Unknown playback sample")
    record = json.loads(data)
    rate = record["rate"]
    rows = record["pose_controls"]
    count = record["samples"]
    if (rate != 30 or len(rows) != math.ceil(count*rate/16000) or
            any(s != i*16000//rate or not 0 <= a <= 1 or not 0 <= b <= 1
                for i, (s, a, b) in enumerate(rows))):
        raise ValueError("Invalid playback clock")
    return dict(rate=rate, hz=16000, count=count, points=rows, digest=POSE[:12])


@dataclass
class Lease:
    dialogue: object
    expires: float
    serial: int = 0
    retired: asyncio.Event = field(default_factory=asyncio.Event)


class LabAPI:
    def __init__(self, host):
        self.host = host
        self.leases = {}
        self.checking = False
        self.catalogue_lock = asyncio.Lock()
        self.pose = pose_data()

    def expire(self, now=None):
        now = time.monotonic() if now is None else now
        for ticket, lease in list(self.leases.items()):
            if lease.expires <= now or lease.dialogue.closed:
                self.leases.pop(ticket).retired.set()
                self.host.disconnect(lease.dialogue)

    def retirement(self, scope):
        """Read-only notification for this lease. Listening never extends its life."""
        if type(scope) is not dict or set(scope) != {"role", "ticket", "version"}:
            raise ValueError("Invalid scope")
        self.expire()
        self._lookup(scope, renew=False)
        return self.leases[scope["ticket"]].retired

    def _lookup(self, payload, *, renew=True):
        key = payload["ticket"]
        lease = self.leases.get(key) if isinstance(key, str) else None
        if (not lease or lease.dialogue.closed or
                lease.dialogue.binding.role != validate_role(payload["role"]) or
                type(payload["version"]) is not int or
                payload["version"] != lease.dialogue.binding.version):
            raise Rejected("cancelled")
        if renew:
            lease.expires = time.monotonic() + LEASE_SECONDS
        return lease.dialogue

    def _sequence(self, body, *, interrupt=False):
        dialogue = self._lookup(body)
        lease = self.leases[body["ticket"]]
        n = body["serial"]
        if type(n) is not int or not 1 <= n < (1 << 53):
            raise ValueError("Invalid request number")
        if n < lease.serial or n == lease.serial and not interrupt:
            raise Rejected("cancelled")
        # A cancellation can arrive before the request it fences. An old
        # cancellation must never invalidate the following question.
        lease.serial = n
        return dialogue

    def snapshot(self):
        return dict(roles=self.host.views(), gates=gates(), pose=self.pose, max_roles=MAX_ROLES)

    def details(self, role):
        info = self.host.state.row(role)
        entries = self.host.state.events(role, 80)
        for event in entries:
            event["session"] = event["session"][:8]
        # Surface the most recent revisions plus both switch targets.
        history = self.host.state.history(role, 32)
        return dict(events=entries, versions=history, revision=info["revision"])

    async def invoke(self, op, body):
        self.expire()

        def only(*names):
            if type(body) is not dict or set(body) != set(names):
                raise ValueError("Unexpected fields")

        if op == "snapshot":
            only()
            return self.snapshot()
        if op == "details":
            only("role")
            return self.details(validate_role(body["role"]))
        if op == "rehearse":
            only()
            if self.checking:
                raise Conflict("Already running")
            self.checking = True
            try:
                # Always initialize fresh, temporary resources. No studio data is imported.
                with tempfile.TemporaryDirectory() as base:
                    return await rehearse(Path(base))
            finally:
                self.checking = False
        if op == "create":
            only("spec")
            async with self.catalogue_lock:
                if len(self.host.state.list()) >= MAX_ROLES:
                    raise Conflict("Role limit")
                return await self.host.create(body["spec"])
        if op == "stage":
            only("role", "revision", "spec")
            validate_role(body["role"])
            return await self.host.stage(body["role"], body["spec"], body["revision"])
        if op in ("activate", "rollback", "start", "stop"):
            only("role", "revision")
            row = await self.host.change(validate_role(body["role"]), op, body["revision"])
            self.expire()
            return row
        if op == "connect":
            only("role", "version", "profile")
            profile = body["profile"]
            if type(profile) is not str or profile not in VISITORS:
                raise Rejected("forbidden")
            visitor = VISITORS[profile]
            dialogue = self.host.connect(body["role"], visitor, body["version"])
            ticket = secrets.token_urlsafe(32)
            self.leases[ticket] = Lease(dialogue, time.monotonic() + LEASE_SECONDS)
            rights = dialogue.binding.grants
            return dict(ticket=ticket, id=dialogue.session[:8], memory="memory_read" in rights,
                        tools=[name for name in TOOLS if "tool:" + name in rights])
        scope = ("ticket", "role", "version")
        if op == "ask":
            only(*scope, "question", "tool", "recall", "serial")
            question = label(body["question"], 500)
            if type(body["recall"]) is not bool or body["tool"] not in (None, *TOOLS):
                raise ValueError("Invalid interaction")
            dialogue = self._sequence(body)
            answer = await self.host.ask(dialogue, question, tool=body["tool"], recall=body["recall"])
            self._lookup(body)
            return dict(role=answer.role, version=dialogue.binding.version, turn=answer.turn,
                        text=answer.text, speaker=answer.speaker, source=answer.source,
                        citations=len(answer.references), elapsed_ms=answer.elapsed_ms)
        if op == "present":
            # A previous ask may have crossed a version switch in flight.
            # This check neither delivers the answer nor consumes its receipt.
            only(*scope, "turn")
            try:
                dialogue = self._lookup(body)
                pending = self.host.pending_reply(dialogue, body["turn"])
            except Rejected:
                pending = None
            return dict(show=pending is not None)
        if op == "delivered":
            only(*scope, "turn")
            dialogue = self._lookup(body)
            status = await self.host.acknowledge(dialogue, body["turn"])
            return dict(status=status)
        if op == "interrupt":
            only(*scope, "serial")
            dialogue = self._sequence(body, interrupt=True)
            dialogue.interrupt()
            return dict(ok=True)
        if op == "disconnect":
            only(*scope)
            # Stop/upgrade may have already removed this lease. Closing it
            # twice is a successful no-op. A live foreign ticket still fails.
            if isinstance(body["ticket"], str) and body["ticket"] not in self.leases:
                return dict(ok=True)
            dialogue = self._lookup(body)
            self.leases.pop(body["ticket"]).retired.set()
            self.host.disconnect(dialogue)
            return dict(ok=True)
        raise Rejected("forbidden")

    async def close(self):
        try:
            self.expire(math.inf)
        finally:
            await self.host.close()
