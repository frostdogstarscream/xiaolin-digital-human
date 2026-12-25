"""Explicit, offline-only merge resolutions for the E6f rehearsal."""
from hashlib import sha256
from pathlib import Path

CORE = "70daad8e4ab1d92faebd9b9907a8bbcd164a631e"
LAB = "f9478f58e63828e79ced747a9af23b8911f32a7a"
NOTES = {"docs/avatar-engine-roadmap.md"}
COUNTS = (554, 159, 78, 1)
SHARED = {
    "gateway50.py": 6, "fay_bridge.py": 0, "voice_engine.py": 0, "rtc_transport.py": 1,
    "session_lifecycle.py": 4, "test_latency50.py": 0, "test_session_lifecycle.py": 0,
}
EXPECTED = {
    "gateway50.py": "da0c5e693d5cf6097483a098604a978341727f23c951b9d0a9ca0972a76afec4",
    "fay_bridge.py": "8534f74f37f8ce9ae831a3a9fb8e34243d056f562b0cd45b201a9c9eae81c490",
    "voice_engine.py": "e1bf6a814c0a568660130738210d9d2784de7ffaaffd19283fe28637bb4717f3",
    "rtc_transport.py": "6c107f27b0bbecdca6b198b20f45f9ccd3783c4ff00a981195bce5a6e9059d97",
    "session_lifecycle.py": "fe48264b951b641e6c34d7457342bdd86ea9bd566f9374fb6d78d7020a8dee3e",
    "test_latency50.py": "7c765449e1d32f1f24d2fb7e53eed1fcb318ab3c667975420b4c86f135428c41",
    "test_session_lifecycle.py": "a8a05eb75c105b2ea2784179b353639f0eca6d884059de922e26c729af63eb69",
    "rtc_path_proof.py": "5b26ffc1716bd7b8cd33f5ecdaabdcf090bc41b7787e0f613aab86f72e330a0c",
    "test_server_media_routes.py": "7024aacfa48d2142761d1ac5f54681282f73d27e415f5b9cde13bd1636919fa5",
}


def resolve(name, n, left, base, right):
    if name == "gateway50.py":
        if n == 0:
            return "from session_lifecycle import SessionLifetime, STANDBY_RELEASED, start_reader\n"
        if n == 1:
            return right.replace("selected_video_codec, server_tracks",
                                 "selected_video_codec, server_tracks, accept_initial_route")
        if n == 2:
            # Retain Main and initial-route checks, the negotiated pair and route identity.
            return left[:left.index("                await self.lifetime.negotiate")] + right
        if n == 3:
            return right.replace('self.end_trace("interrupted")', 'self.end_trace(phase)')
        if n == 4:
            return left.replace("if self.p:self.p.flush_talk()", "if self.media:self.media.cancel()")
        if n == 5:
            # Reject stale administrative requests before the plugin checks the destination.
            return left + right
    if name == "rtc_transport.py" and not base:
        return left + right
    if name != "session_lifecycle.py":
        raise ValueError("Unexpected conflict")
    if n == 0:
        return right.replace("await cancel_children", "pending = await cancel_children")
    if n == 1:
        return """        released = False
        if closed and (not s.pc or getattr(s.pc, "connectionState", None) == "closed"):
            released = await self._step("media_release", lambda: self._release_media(s, stopped, media, pc), 1)
        if code == STANDBY_RELEASED:
            if (not stopped or not released or not self.media_released or not listened or pending
                    or self.retiring or self.late or not s.pc or not s.media or not current()):
                code = 1000
"""
    if n == 2:
        return "    async def _release_media(self, s, stopped, media, pc):\n"
    return right.replace("not s.media.release()", "s.media.release() is not True").replace(
        's.lifetime.counts["media_release_deferred"] += 1',
        'self.counts["media_release_deferred"] += 1\n            return\n        self.media_released = True')


def adjust(name, merged):
    if name == "gateway50.py":
        merged = merged.replace("and self.pc and self.player", "and self.pc and self.media")
        release = merged.index("    async def release_standby")
        start = merged.index("        if getattr(self.gateway.transport,'verified_release'", release)
        end = merged.index("        await self.close(code=STANDBY_RELEASED)", start)
        merged = merged[:start] + """        try:
            tracks = server_tracks(self.media)
        except (ValueError, AttributeError):
            return False
        if self.ws.closed or tracks.video is tracks.audio:
            return False
        if getattr(self.gateway.transport, 'verified_release', False) is True:
            proof = self.path_proof
            media, peer = self.media, self.pc
            video, audio = tracks.video, tracks.audio
            gateway, socket = self.gateway, self.ws
            routes = getattr(gateway, 'media_routes', None)
            role = self.current_avatar_id()
            rev = self.gateway.settings.value.get('revision')
            if (not proof or await proof.retired() is not True or proof is not self.path_proof
                    or self.ws is not socket or socket.closed or self.gateway is not gateway or not self._releasable()
                    or self.pc is not peer or self.media is not media or self.current_avatar_id() != role
                    or getattr(self.gateway, 'media_routes', None) is not routes
                    or self.gateway.settings.value.get('revision') != rev):
                return False
            try:
                after = server_tracks(media)
            except (ValueError, AttributeError):
                return False
            if after.video is not video or after.audio is not audio:
                return False
""" + merged[end:]
    if name == "session_lifecycle.py":
        merged = merged.replace("if not media.release():", "if media.release() is not True:")
        marker = '            counts["background_timeouts"] += len(pending)'
        if merged.count(marker) != 1:
            raise ValueError("Pending tasks cannot be verified")
        merged = merged.replace(marker, marker + "\n        return pending\n    return ()")
        # Select only the retiring owner's objects before the first cleanup task can yield.
        merged = merged.replace('        await self.closing.run(owner, lambda: self._cleanup(owner, code))',
                                '''        media, pc, socket = owner.media, owner.pc, owner.ws
        current = None
        if code == STANDBY_RELEASED:
            gateway, proof = owner.gateway, owner.path_proof
            routes = getattr(gateway, "media_routes", None)
            role, revision = owner.current_avatar_id(), gateway.settings.value.get("revision")

            def current():
                return (gateway.owner is owner and owner.gateway is gateway and owner.path_proof is proof
                        and getattr(gateway, "media_routes", None) is routes and owner.ws is socket
                        and owner.current_avatar_id() == role and gateway.settings.value.get("revision") == revision
                        and owner.pc is pc and owner.media is media)

        await self.closing.run(owner, lambda: self._cleanup(owner, code, media, pc, socket, current))''')
        merged = merged.replace('def _cleanup(self, s, code):', 'def _cleanup(self, s, code, media, pc, socket, current):')
        start = merged.index('    async def _cleanup(')
        cleanup = merged[start:].replace('s.media', 'media').replace('s.pc', 'pc').replace('s.ws', 'socket')
        merged = merged[:start] + cleanup
    if name == "test_session_lifecycle.py":
        merged = merged.replace("s.player = gw.XiaolinPlayer(NS())", "s.player = live.XiaolinPlayer(NS())")
    return merged


def guarded_write(target, source):
    data = source.encode("utf8")
    if sha256(data).hexdigest() != EXPECTED[target.name]:
        raise ValueError("Review required for " + target.name)
    compile(source, target.name, "exec")
    target.write_bytes(data)


def prepare_extra(gate):
    (gate / "test_verified.py").write_bytes(Path(__file__).with_name("binding_probe.py").read_bytes())
    route = gate / "rtc_path_proof.py"
    # Legacy owners expose a player. Foreign owners expose two server tracks.
    patched = route.read_text("utf8").replace("    def ready():", '''    def routed():
        if not hasattr(owner, 'media'):
            return owner.player is not None
        from rtc_transport import server_tracks
        try:
            tracks = server_tracks(owner.media)
            return tracks.video is not tracks.audio
        except (ValueError, AttributeError):
            return False

    def ready():''').replace("and owner.player is not None", "and routed()")
    guarded_write(route, patched)

    # Give the older fixture a real host method without constructing any services.
    fixture = gate / "test_server_media_routes.py"
    patched = fixture.read_text("utf8").replace(
        "        host = NS(settings_lock=asyncio.Lock(), media_routes=routes(AsyncMock()),",
        "        host = object.__new__(gw.Gateway)\n"
        "        host.settings_lock, host.media_routes = asyncio.Lock(), routes(AsyncMock())"
    ).replace(
        '                  settings=NS(value={"avatar_id": "studio-amber", "lipsync_backend": "shape"}))',
        '        host.settings=NS(value={"avatar_id": "studio-amber", "lipsync_backend": "shape"})')
    guarded_write(fixture, patched)
