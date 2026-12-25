"""Single-owner RTC lifecycle. No CUDA, model or hosting dependencies."""
import asyncio
from collections import Counter
import logging
import weakref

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


# A server-only close code, scoped to the isolated standby handoff.
# The client cannot elect this code by closing its end of the socket.
STANDBY_RELEASED = 4012


class StandbyBinding:
    """Resources owned by one isolated standby handoff, never by the next peer."""

    def __init__(self, s):
        self.gateway = s.gateway
        self.policy = s.gateway.transport
        self.verified = getattr(self.policy, "verified_release", False) is True
        state = s.gateway.settings.value
        self.role, self.revision = state.get("avatar_id"), state.get("revision")
        self.proof = s.path_proof
        self.pc, self.ws, self.player, self.p = s.pc, s.ws, s.player, s.p
        self.audio, self.video = getattr(s.player, "audio", None), getattr(s.player, "video", None)
        self.release_render = getattr(s, "release_render", None)
        self.performance = getattr(s, "performance", None)
        self.video_preparation = getattr(s, "video_preparation", None)

    def current(self, s):
        if s.gateway is not self.gateway or self.gateway.owner is not s:
            return False
        state = getattr(self.gateway.settings, "value", None)
        return (isinstance(state, dict) and isinstance(self.role, str) and self.role.strip()
                and self.policy is self.gateway.transport and self.policy.standby_release is True
                and self.verified == (getattr(self.policy, "verified_release", False) is True)
                and self.proof is s.path_proof and self.ws is s.ws and not self.ws.closed
                and self.role == state.get("avatar_id") and self.revision == state.get("revision")
                and self.pc is s.pc and self.p is s.p and self.player is s.player
                and self.audio is not None and self.video is not None and self.audio is not self.video
                and self.audio is getattr(s.player, "audio", None)
                and self.video is getattr(s.player, "video", None)
                and self.release_render is getattr(s, "release_render", None)
                and self.video_preparation is getattr(s, "video_preparation", None)
                and self.performance is getattr(s, "performance", None))


class SessionLifetime:
    """Ensure that disconnects, failed negotiation and shutdown share one cleanup."""

    def __init__(self, session):
        # Session owns this helper. Retain the owner strongly only while an
        # operation is in progress, including a cancelled caller's cleanup.
        self._session = weakref.ref(session)
        self.watch = MediaWatch(session.created_at)
        self.closing = self.negotiating = None
        self.retiring = set()
        self.late = set()
        self.media_released = False
        self.counts = getattr(session.gateway, "lifecycle_counts", Counter())

    @property
    def session(self):
        return self._session()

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

    async def release_standby(self, clear_queue):
        """Only the isolated, still-silent owner may request a 4012 handoff."""
        owner = self.session

        def ready():
            return (owner.gateway.transport.standby_release and owner.gateway.owner is owner
                    and not owner.closed and not owner.awake and owner.wake_listening and not owner.provider
                    and not owner.fay_active and not owner.user_speaking and not owner.playback_active
                    and owner.idle.is_set() and owner.player and self.negotiating is None
                    and getattr(owner.pc, "connectionState", None) == "connected")

        if not ready():
            return False
        binding = StandbyBinding(owner)
        if not binding.current(owner):
            return False
        if binding.verified:
            if (not binding.proof or await binding.proof.retired() is not True
                    or not binding.current(owner) or not ready()):
                return False
        await self._close_once(STANDBY_RELEASED, clear_queue, binding)
        return True

    async def close(self, code, clear_queue):
        # A caller supplying the status code alone has not proven retirement.
        await self._close_once(1000 if code == STANDBY_RELEASED else code, clear_queue, None)

    async def _close_once(self, code, clear_queue, binding):
        if self.closing is None:
            self.session.closed = True
            self.closing = asyncio.create_task(self._cleanup(self.session, code, clear_queue, binding))
        await asyncio.shield(self.closing)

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
                task.result()
                return True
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
            await self._step("provider_close", provider.close, 6)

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
            s.reader = asyncio.create_task(s.receive_provider(fresh))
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

    async def _cleanup(self, s, code, clear_queue, binding):
        # Ordinary closes keep the normal negotiation/teardown sequence. A
        # standby receiver must still own the very same resources after awaits.
        media = binding if binding is not None else s
        if getattr(media, "video_preparation", None):
            media.video_preparation.discard()
        if getattr(media, "performance", None):
            try:
                media.performance.close()
            except Exception as exc:
                self.counts["observer_close_errors"] += 1
                log.warning("Monitor cleanup failed (%s)", type(exc).__name__)
        if self.negotiating is not None:
            handshake = self.negotiating
            handshake.cancel()
            await self._step("negotiation_close", lambda: handshake, 1)
        # A timed-out sleep may have already detached its connection. Wait for
        # that owner as well, without closing a different socket twice.
        listened = await self._step("stop_listening", s.stop_listening, 5)
        await self.retire_provider()
        if self.retiring:
            await asyncio.wait(tuple(self.retiring), timeout=7.5)
        pending = ()
        tasks = [t for t in s.background if not t.done()]
        if tasks:
            for task in tasks:
                task.cancel()
            _, pending = await asyncio.wait(tasks, timeout=2)
            if pending:
                self.counts["background_timeouts"] += len(pending)
        stopped = not media.player or await self._step("player_stop", lambda: self._stop_player(media, clear_queue), 9)
        # A browser may submit its offer while still gathering ICE. In aioice
        # 0.12 an unfinished check then waits for more candidates even after
        # its socket closes. End trickle on this *retiring* peer only, so
        # connect() can consume the close signal and cancel its STUN retries.
        ice = getattr(media.pc, "iceConnectionState", None)
        if (ice == "checking" or (ice == "new" and getattr(media.pc, "remoteDescription", None))):
            if await self._step("ice_finish", lambda: media.pc.addIceCandidate(None), .5):
                self.counts["ice_finished_on_close"] += 1
        closed = not media.pc or await self._step("peer_close", media.pc.close, 5)
        # Once the sender has stopped and the render thread has exited, no
        # producer can refill the queues or touch the per-session caches.
        released = False
        if stopped and closed and (not media.pc or getattr(media.pc, "connectionState", None) == "closed"):
            released = await self._step("media_release", lambda: self._release_media(media, clear_queue), 1)
        if code == STANDBY_RELEASED:
            worker = getattr(media.player, "_HumanPlayer__thread", None)
            if (not released or not self.media_released or not listened or pending or self.retiring or self.late
                    or not media.pc or not media.player or (worker and worker.is_alive())):
                code = 1000

        async def close_socket():
            # The step runs on a new task. Recheck at the actual send, after
            # cleanup callbacks and any intervening event-loop work.
            if code == STANDBY_RELEASED and not binding.current(s):
                self.counts["standby_binding_changed"] += 1
                await media.ws.close(code=1000)
            else:
                await media.ws.close(code=code)

        if not media.ws.closed:
            await self._step("socket_close", close_socket, 3)
        self.counts["closed"] += 1

    async def _release_media(self, s, clear_queue):
        if s.pc:
            pacer = getattr(s.pc, "video_pacer", None)
            if pacer:
                if callable(finish := getattr(getattr(s,"performance",None),"finish_transport",None)):
                    try:
                        finish(pacer)
                    except Exception:
                        # Telemetry is best effort. Always detach and drain.
                        pass
                pacer.detach(s.pc)
            # aiortc 1.14 keeps retransmit payloads after stop. Only discard
            # this peer's copies after close has returned, never on reconnect.
            for sender in getattr(s.pc, "getSenders", tuple)():
                if getattr(s, "video_preparation", None):
                    s.video_preparation.release_unused(sender)
                history = getattr(sender, "_RTCRtpSender__rtp_history", None)
                if isinstance(history, dict):
                    history.clear()
        if s.player:
            thread = getattr(s.player, "_HumanPlayer__thread", None)
            if thread and thread.is_alive():
                return
            for track in self._tracks(s):
                clear_queue(track._queue)
        if callable(release := getattr(s.p, "release_session_buffers", None)):
            release()
        if callable(release_render := getattr(s, "release_render", None)):
            release_render()
        self.media_released = True

    @staticmethod
    def _tracks(media):
        if isinstance(media, StandbyBinding):
            return media.audio, media.video
        return media.player.audio, media.player.video

    async def _stop_player(self, media, clear_queue):
        player = media.player
        # LiveTalking exposes no async shutdown API. Keep the pinned adapter
        # in one place and let its normal track stop run on peer.close().
        quit_event = getattr(player, "_HumanPlayer__thread_quit", None)
        if quit_event:
            quit_event.set()
        for track in self._tracks(media):
            clear_queue(track._queue)
        thread = getattr(player, "_HumanPlayer__thread", None)
        if thread:
            await asyncio.to_thread(thread.join, 8)
            if thread.is_alive():
                self.counts["render_join_timeouts"] += 1
