"""Pinned player integration. Private track and queue access stays here."""
import asyncio
import os
import threading
import weakref
from pathlib import Path
import time

import engine50 as engine
from server.webrtc import HumanPlayer
import kiosk_policy as kiosk
from render_backend import Delivery, live_capabilities

RUNTIME_ROOT = engine.ROOT


class XiaolinPlayer(HumanPlayer):
    def prepare_render(self):
        # The pinned player owns and joins the same thread that later sends
        # the media. CUDA initialization is thread-specific on the T4.
        presenter = getattr(self, '_HumanPlayer__container', None)
        if (not kiosk.PEIZONG or os.getenv('PEIZONG_EARLY_RENDER', '1') != '1'
                or getattr(self, '_HumanPlayer__thread', False) is not None
                or getattr(getattr(presenter, 'opt', None), 'avatar_id', None) != 'peizong'):
            return
        self._first_request = presenter.media_demand = threading.Event()
        super()._start(self.video)

    def _start(self, track):
        super()._start(track)
        if request := getattr(self, '_first_request', None):
            self._first_request = None
            request.set()

    def get_buffer_size(self):
        if kiosk.PEIZONG:
            # Both tracks carry exactly one 20 ms unit per rendered frame.
            # A stalled audio consumer must not block the producer in put().
            return max(self.audio._queue.qsize(), self.video._queue.qsize())
        return super().get_buffer_size()

    def _stop(self, track):
        # The pinned player's synchronous join would otherwise run inside
        # aiortc on the event loop. SessionLifetime joins off the loop.
        thread = getattr(self, '_HumanPlayer__thread', None)
        if kiosk.PEIZONG and thread and thread.is_alive():
            started = self._HumanPlayer__started
            started.discard(track)
            if not started:
                self._HumanPlayer__thread_quit.set()
            return
        super()._stop(track)

    def notify(self,eventpoint):
        if eventpoint and eventpoint.get('status')=='start':
            eventpoint['_track_at']=time.monotonic()
        super().notify(eventpoint)

    def push_video(self,frame):
        # The H.264 encoder consumes YUV420P. Convert once in the renderer
        # and transfer ownership of that array without a BGR frame copy.
        import cv2
        from av import VideoFrame
        yuv=cv2.cvtColor(frame,cv2.COLOR_BGR2YUV_I420)
        make_frame=getattr(VideoFrame,'from_numpy_buffer',VideoFrame.from_ndarray)
        self.video._queue.put((make_frame(yuv,format='yuv420p'),None))
        if getattr(self,'media_probe',None):
            self.media_probe.pushed(time.monotonic())


class LiveMedia:
    """Adapter for the pinned presenter and its single render thread."""

    def __init__(self, presenter=None, release=None, *, capabilities=None):
        self.capabilities = capabilities or live_capabilities("wav2lip")
        self.presenter = presenter
        self.release_render = release
        self.tracks = None
        self._released = False
        self._stopping = False

    @classmethod
    def open(cls, renderer, options, callback, avatar, *, optimized, advance_idle,
             monitor=None, validation=False):
        spec = getattr(renderer, 'capabilities', None) or live_capabilities("wav2lip")
        spec.require(Delivery.SERVER, interrupt=True)
        media = cls(*renderer.presenter(options, callback, avatar), capabilities=spec)
        try:
            if advance_idle:
                media.presenter.asr.advance_idle = True
            media.tracks = (XiaolinPlayer if optimized else HumanPlayer)(media.presenter)
            if monitor:
                media.tracks.trace_sender = validation
                media.tracks.media_probe = monitor.start(validation=validation)
            return media
        except BaseException:
            # No track was handed to a sender, so the producer cannot have begun.
            media.release()
            raise

    @property
    def generation(self):
        return self.presenter.generation

    @property
    def chunk(self):
        return getattr(self.presenter, 'chunk', 320) or 320

    @property
    def motion(self):
        return getattr(self.presenter, 'motion', None)

    @property
    def stats(self):
        return getattr(self.presenter, 'stats', {})

    @property
    def error(self):
        return getattr(self.presenter, 'error', None)

    def queue_depth(self):
        queue = getattr(getattr(self.presenter, 'asr', None), 'queue', None)
        return queue.qsize() if queue else 0

    def idle(self):
        queue = getattr(getattr(self.presenter, 'asr', None), 'queue', None)
        return (not self.motion and not getattr(self.presenter, 'pending_audio', None)
                and queue is not None and queue.empty())

    def can_request_motion(self):
        transition = getattr(self.presenter, 'transitions', None)
        return (not self._stopping and not self.motion and
                not (transition and (getattr(transition, 'pending', None)
                                     or getattr(transition, 'phase', 'idle') != 'idle')))

    def request_motion(self, name):
        if not self._stopping:
            return self.presenter.request_motion(name)

    def switch_assets(self, assets, avatar):
        if (self._stopping or not hasattr(self.presenter, 'switch_assets')
                or not hasattr(assets, 'bundle')):
            return False
        bundle = assets.bundle(avatar)
        if getattr(bundle, 'avatar_id', avatar) != avatar:
            raise ValueError('Unexpected avatar bundle')
        self.presenter.switch_assets(bundle)
        return True

    def enqueue(self, wave, metadata, *, start, end, generation):
        if self._stopping or generation != self.generation:
            return False
        self.presenter.enqueue_stream(wave, metadata, start=start, end=end, generation=generation)
        return True

    def cancel(self):
        if self.presenter is not None and not self._stopping:
            self.presenter.flush_talk()

    def _drain(self):
        if self.tracks is not None:
            for track in (self.tracks.audio, self.tracks.video):
                engine.base.clear_queue(track._queue)

    async def stop(self):
        self._stopping = True
        if self._released or self.tracks is None:
            return True
        quit_event = getattr(self.tracks, '_HumanPlayer__thread_quit', None)
        if quit_event:
            quit_event.set()
        self._drain()
        thread = getattr(self.tracks, '_HumanPlayer__thread', None)
        if thread:
            await asyncio.to_thread(thread.join, 8)
            return not thread.is_alive()
        return True

    def release(self):
        if self._released:
            return True
        thread = getattr(self.tracks, '_HumanPlayer__thread', None)
        if thread and thread.is_alive():
            return False
        self._stopping = True
        self._drain()
        if callable(release := getattr(self.presenter, 'release_session_buffers', None)):
            release()
        self._released = True
        if callable(self.release_render):
            self.release_render()
        return True


class LegacyBindings:
    """Compatibility for old presenter probes. Universal sessions use media."""

    def _attach_legacy_media(self,aid,avatars,*,check_alignment=False):
        owner = weakref.ref(self)
        def callback(event):
            current = owner()
            if current is not None and not current.closed:
                current.gateway.loop.call_soon_threadsafe(current._schedule_playback,event)
        renderer=self.gateway.renderer
        opt=renderer.options(self.id,aid)
        if check_alignment or (kiosk.PEIZONG and getattr(self,'acceptance',False)):
            opt.check_alignment=True
        if self.validation:
            opt.check_alignment=True
            if Path('/formal/.validating').read_bytes()==b'control':
                opt.r=10
        self.media=LiveMedia.open(
            renderer,opt,callback,aid,
            optimized=(kiosk.PEIZONG or avatars==('xiaolin',))
                      and self.gateway.settings.value['lipsync_backend']=='wav2lip',
            advance_idle=(getattr(self,'acceptance',False) and renderer.backend=='dit-v2'
                          and getattr(self.gateway.transport,'trial','') in ('headstart','combo','stable','b3')),
            monitor=getattr(self,'performance',None) if kiosk.PEIZONG else None,
            validation=getattr(self,'acceptance',False))

    def _legacy(self):
        if self.media is None:
            self.media = LiveMedia()
        if not isinstance(self.media, LiveMedia):
            raise TypeError('This session has no LiveTalking presenter')
        return self.media

    @property
    def p(self):
        return self.media.presenter if isinstance(self.media, LiveMedia) else None

    @p.setter
    def p(self, value):
        self._legacy().presenter = value

    @property
    def player(self):
        return self.media.tracks if isinstance(self.media, LiveMedia) else None

    @player.setter
    def player(self, value):
        self._legacy().tracks = value

    @property
    def release_render(self):
        return self.media.release_render if isinstance(self.media, LiveMedia) else None

    @release_render.setter
    def release_render(self, value):
        self._legacy().release_render = value
