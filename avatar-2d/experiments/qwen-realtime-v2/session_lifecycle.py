"""Single-owner RTC lifecycle. No CUDA, model or hosting dependencies."""
import asyncio
from collections import Counter
import logging
import weakref

log = logging.getLogger("avatar.lifecycle")


class ConnectionOwner:
    """Each adoption has its own identity, even if a transport object is reused."""
    _provider = None
    connection_token = None

    @property
    def provider(self):
        return self._provider

    @provider.setter
    def provider(self, value):
        self._provider = value
        self.connection_token = object() if value is not None else None

    def owns_connection(self, token):
        return token is not None and not self.closed and self.connection_token is token


def start_reader(session, provider):
    token = session.connection_token

    async def read():
        if session.owns_connection(token) and session.provider is provider:
            await session.receive_provider(provider)
    return asyncio.create_task(read())


def follow(session, coroutine, counts):
    tasks = session.background
    def finished(task):
        tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            counts["background_errors"] += 1
            log.warning("Background task failed (%s)", type(task.exception()).__name__)
    task = asyncio.create_task(coroutine)
    tasks.add(task)
    task.add_done_callback(finished)
    if session.closed:
        task.cancel()
    return task


async def cancel_children(tasks, counts, timeout=2):
    children = [t for t in tasks if not t.done() and t is not asyncio.current_task()]
    if children:
        for child in children:
            child.cancel()
        _, pending = await asyncio.wait(children, timeout=timeout)
        if pending:
            counts["background_timeouts"] += len(pending)


class CloseOnce:
    """The first caller owns shutdown. A cancelled waiter cannot abort teardown."""
    def __init__(self):
        self.task = None

    async def run(self, owner, shutdown):
        if self.task is None:
            owner.closed = True
            self.task = asyncio.create_task(shutdown())
        await asyncio.shield(self.task)


class MediaWatch:
    """Measure actual time spent in each ICE state, not monitor iterations."""

    def __init__(self, now):
        self.state = "absent"
        self.since = self.last_video = now
        self.frames = None

    def inspect(self, session, now):
        pc = session.pc
        state = pc.connectionState if pc is not None else "absent"
        if state != self.state:
            self.state, self.since, self.last_video = state, now, now
            self.frames = None
        if session.ws.closed:
            return "socket_closed"
        if state in ("failed", "closed"):
            return "rtc_" + state
        if state != "connected":
            # Allow the client to recover a transient disconnect before the
            # server releases it. HTTP gathering / offer have separate budgets.
            timeout = {"absent": 20, "disconnected": 10}.get(state, 35)
            if now - self.since >= timeout:
                return "rtc_" + state + "_timeout"
            return None
        if session.media and session.media.error:
            return "render_failed"
        frames = session.media.stats.get("video_frames") if session.media else None
        if isinstance(frames, int):
            if self.frames != frames:
                self.frames, self.last_video = frames, now
            elif now - self.last_video >= 12:
                return "render_stalled"
        return None


class SessionLifetime:
    """Ensure that disconnects, failed negotiation and shutdown share one cleanup."""

    def __init__(self, session):
        # Session owns this helper. Retain the owner strongly only while an
        # operation is in progress, including a cancelled caller's cleanup.
        self._session = weakref.ref(session)
        self.watch = MediaWatch(session.created_at)
        self.closing = CloseOnce()
        self.negotiating = None
        self.retiring = set()
        self.late = set()
        self.counts = getattr(session.gateway, "lifecycle_counts", Counter())

    @property
    def session(self):
        return self._session()

    def background(self, coroutine):
        return follow(self.session, coroutine, self.counts)

    async def acquire_media(self, allocation):
        """Keep cancellation of the offer independent of the plugin's cleanup."""
        pending = asyncio.create_task(allocation)
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            # The grant can race the timeout. Even a task that is already
            # done can own unclaimed buffers and must be inspected.
            pending.cancel()
            cleanup = asyncio.create_task(self._retire_allocation(pending))
            self.late.add(cleanup)
            cleanup.add_done_callback(self._late_result)
            raise

    async def _retire_allocation(self, pending):
        try:
            media = await pending
        except asyncio.CancelledError:
            return
        self.counts["late_media_allocations"] += 1
        await self.discard_unattached(media)

    async def discard_unattached(self, media):
        if await self._step("unattached_stop", lambda: self._stop_player(media), 9):
            if not media.release():
                self.counts["media_release_deferred"] += 1

    async def negotiate(self, coroutine):
        task = self.negotiating = asyncio.create_task(coroutine)
        try:
            await asyncio.wait_for(task, timeout=15)
        finally:
            self.negotiating = None

    async def close(self, code):
        owner = self.session
        await self.closing.run(owner, lambda: self._cleanup(owner, code))

    def _late_result(self, task):
        self.late.discard(task)
        if not task.cancelled() and task.exception() is not None:
            self.counts["late_close_errors"] += 1

    async def _step(self, stage, operation, timeout):
        """Do not let cancellation-resistant library cleanup block other resources."""
        task = None
        try:
            task = asyncio.ensure_future(operation())
            done, _ = await asyncio.wait([task], timeout=timeout)
            if not done:
                self.counts[stage + "_timeouts"] += 1
                return
            if not task.cancelled():
                # Completion alone does not establish that the producer stopped.
                return task.result() is not False
        except Exception as exc:
            self.counts[stage + "_errors"] += 1
            log.warning("Session cleanup %s failed (%s)", stage, type(exc).__name__)
        finally:
            if task is not None and not task.done():
                self.late.add(task)
                task.add_done_callback(self._late_result)
                task.cancel()

    async def _finish_provider(self, reader, provider):
        if reader:
            reader.cancel()
            await self._step("reader_close", lambda: reader, 1)
        if provider and hasattr(provider, "close"):
            from realtime_models import channel_for
            await self._step("provider_close", channel_for(provider).close, 6)

    def _retire(self, reader, provider):
        task = asyncio.create_task(self._finish_provider(reader, provider))
        self.retiring.add(task)
        task.add_done_callback(self.retiring.discard)
        return task

    async def replace_for_question(self, old, fresh, valid, timeout=1.2):
        """Connect before detaching. No speech goes to a speculative connection."""
        s = self.session
        dial = asyncio.create_task(fresh.connect())
        adopted = False
        try:
            done, _ = await asyncio.wait([dial], timeout=timeout)
            if not done or dial.cancelled() or dial.exception() is not None:
                return False
            if s.closed or s.provider is not old or not valid():
                return False
            # From this point to the caller enqueueing the question, do not
            # yield. A stop, page close or new wake always sees a single owner.
            reader = s.reader
            s.provider = fresh
            s.reader = start_reader(s, fresh)
            s.inputs.clear()
            s.model_connects += 1
            adopted = True
            self._retire(reader, old)
            return True
        finally:
            if not adopted:
                # Even cancellation during connect must dispose of a late socket.
                self._retire(dial if not dial.done() else None, fresh)

    async def retire_provider(self):
        """Detach atomically. An interrupted sleep must still finish closing its own socket."""
        s = self.session
        reader, s.reader = s.reader, None
        provider, s.provider = s.provider, None
        if reader is asyncio.current_task():
            reader = None
        if reader or provider:
            await asyncio.shield(self._retire(reader, provider))

    async def _cleanup(self, s, code):
        if getattr(s, "video_preparation", None):
            s.video_preparation.discard()
        if getattr(s, "performance", None):
            try:
                s.performance.close()
            except Exception as exc:
                self.counts["observer_close_errors"] += 1
                log.warning("Monitor cleanup failed (%s)", type(exc).__name__)
        if self.negotiating is not None:
            handshake = self.negotiating
            handshake.cancel()
            await self._step("negotiation_close", lambda: handshake, 1)
        # A timed-out sleep may have already detached its connection. Wait for
        # that owner as well, without closing a different socket twice.
        await self._step("stop_listening", s.stop_listening, 5)
        await self.retire_provider()
        if self.retiring:
            await asyncio.wait(tuple(self.retiring), timeout=7.5)
        await cancel_children(s.background, self.counts)
        stopped = not s.media or await self._step("player_stop", lambda: self._stop_player(s.media), 9)
        # A browser may submit its offer while still gathering ICE. In aioice
        # 0.12 an unfinished check then waits for more candidates even after
        # its socket closes. End trickle on this *retiring* peer only, so
        # connect() can consume the close signal and cancel its STUN retries.
        ice = getattr(s.pc, "iceConnectionState", None)
        if (ice == "checking" or (ice == "new" and getattr(s.pc, "remoteDescription", None))):
            if await self._step("ice_finish", lambda: s.pc.addIceCandidate(None), .5):
                self.counts["ice_finished_on_close"] += 1
        closed = not s.pc or await self._step("peer_close", s.pc.close, 5)
        # Once the sender has stopped and the render thread has exited, no
        # producer can refill the queues or touch the per-session caches.
        if closed and (not s.pc or getattr(s.pc, "connectionState", None) == "closed"):
            await self._step("media_release", lambda: self._release_media(s, stopped), 1)
        if not s.ws.closed:
            await self._step("socket_close", lambda: s.ws.close(code=code), 3)
        self.counts["closed"] += 1

    @staticmethod
    async def _release_media(s, stopped):
        if s.pc:
            from rtc_transport import release_peer
            release_peer(s.pc, getattr(s, "video_preparation", None), getattr(s, "performance", None))
        if s.media and (not stopped or not s.media.release()):
            s.lifetime.counts["media_release_deferred"] += 1

    async def _stop_player(self, media):
        if await media.stop() is not True:
            self.counts["render_join_timeouts"] += 1
            return False
        return True
