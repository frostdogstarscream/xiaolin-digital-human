"""Single-owner RTC lifecycle. No CUDA, model or hosting dependencies."""
import asyncio
from collections import Counter
import logging

log = logging.getLogger("avatar.lifecycle")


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
        if getattr(session.p, "error", None):
            return "render_failed"
        frames = getattr(session.p, "stats", {}).get("video_frames")
        if isinstance(frames, int):
            if self.frames != frames:
                self.frames, self.last_video = frames, now
            elif now - self.last_video >= 12:
                return "render_stalled"
        return None


class SessionLifetime:
    """Ensure that disconnects, failed negotiation and shutdown share one cleanup."""

    def __init__(self, session):
        self.session = session
        self.watch = MediaWatch(session.created_at)
        self.closing = self.negotiating = None
        self.counts = getattr(session.gateway, "lifecycle_counts", Counter())

    def background(self, coroutine):
        tasks = self.session.background
        def finished(task):
            tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                self.counts["background_errors"] += 1
                log.warning("Background task failed (%s)", type(task.exception()).__name__)
        task = asyncio.create_task(coroutine)
        tasks.add(task)
        task.add_done_callback(finished)
        if self.session.closed:
            task.cancel()
        return task

    async def negotiate(self, coroutine):
        task = self.negotiating = asyncio.create_task(coroutine)
        try:
            await asyncio.wait_for(task, timeout=15)
        finally:
            self.negotiating = None

    async def close(self, code, clear_queue):
        if self.closing is None:
            self.session.closed = True
            self.closing = asyncio.create_task(self._cleanup(code, clear_queue))
        await asyncio.shield(self.closing)

    async def _step(self, stage, operation, timeout):
        try:
            await asyncio.wait_for(operation(), timeout)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
        except Exception as exc:
            self.counts[stage + "_errors"] += 1
            log.warning("Session cleanup %s failed (%s)", stage, type(exc).__name__)

    async def _cleanup(self, code, clear_queue):
        s = self.session
        if getattr(s, "performance", None):
            s.performance.close()
        if self.negotiating is not None:
            self.negotiating.cancel()
            await asyncio.gather(self.negotiating, return_exceptions=True)
        # Release in independent steps. A failed model close must not strand
        # the peer, its TURN allocation, the rendering thread or the socket.
        await self._step("stop_listening", s.stop_listening, 5)
        if s.reader and not s.reader.done():
            s.reader.cancel()
            await asyncio.gather(s.reader, return_exceptions=True)
        if s.provider:
            await self._step("provider_close", s.provider.close, 3)
            s.provider = None
        tasks = [t for t in s.background if not t.done()]
        if tasks:
            for task in tasks:
                task.cancel()
            _, pending = await asyncio.wait(tasks, timeout=2)
            if pending:
                self.counts["background_timeouts"] += len(pending)
        if s.player:
            await self._step("player_stop", lambda: self._stop_player(clear_queue), 9)
        if s.pc:
            await self._step("peer_close", s.pc.close, 5)
        if not s.ws.closed:
            await self._step("socket_close", lambda: s.ws.close(code=code), 3)
        self.counts["closed"] += 1

    async def _stop_player(self, clear_queue):
        player = self.session.player
        # LiveTalking exposes no async shutdown API. Keep the pinned adapter
        # in one place and let its normal track stop run on peer.close().
        quit_event = getattr(player, "_HumanPlayer__thread_quit", None)
        if quit_event:
            quit_event.set()
        for track in (player.audio, player.video):
            clear_queue(track._queue)
        thread = getattr(player, "_HumanPlayer__thread", None)
        if thread:
            await asyncio.to_thread(thread.join, 8)
            if thread.is_alive():
                self.counts["render_join_timeouts"] += 1
