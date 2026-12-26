"""Rehearse B4.137 with E6k in a disposable directory, never on a service."""
from hashlib import sha256
from pathlib import Path
import e6

CORE = 'b1495f5169907122dad095f66fb83f3cdb4c9043'
LAB = '9182db9771667e341726927f1aaee40b3b2274c1'
NOTES = e6.NOTES
COUNTS = (599, 164, 101, 1)
SHARED = {**e6.SHARED, 'session_lifecycle.py': 6, 'realtime_models.py': 0}
EXPECTED = {
    "gateway50.py": "5599db59d5113d5aecce614b8685dedb35b71d89f2085f47f4e848644e864bbe",
    "fay_bridge.py": "8534f74f37f8ce9ae831a3a9fb8e34243d056f562b0cd45b201a9c9eae81c490",
    "voice_engine.py": "63f64c99d252c37512e1664ac82345ab7952963154877f19c603c0be4de16866",
    "rtc_transport.py": "6c107f27b0bbecdca6b198b20f45f9ccd3783c4ff00a981195bce5a6e9059d97",
    "session_lifecycle.py": "6b32071a10f21db5e5b223b1e044ed5a940974fe63bbbab7f3dd3557a6290b91",
    "test_latency50.py": "eccad3d01a079e857f5a55c0df9485783488a53f629c4e1fadf67db649c63f8a",
    "test_session_lifecycle.py": "a8a05eb75c105b2ea2784179b353639f0eca6d884059de922e26c729af63eb69",
    "realtime_models.py": "ce3d3708c5b00010bdd939068a3e01c3fa51cc2ff960367073662fe3f59b297b",
    "handoff_probe.py": "b1d112fb8570c91cf38bdeafc075aaff7f5ffc8f282cb4c84cfdf37dc900b94e",
    "retiring_media.py": "eb6971b13cbd73b2a28c82d8a27fbd8469207ca581a3ea5f0f6c3a513a9bcea5",
    "test_standby_owner.py": "b4a2a8c061d3d8f123d7e9ce6ec0a710f35b52a2d7cc45820b1fa0c96f3e7b7b"
}


def resolve(name, n, left, base, right):
    if name == 'session_lifecycle.py':
        # Retain the latest retirement checks and timeouts. Adapt only
        # media ownership and the pinned cleanup below.
        return left
    if name == 'gateway50.py' and n == 0:
        return right.replace('ProviderError,', 'ProviderError,ProviderAccountError,')
    return e6.resolve(name, n, left, base, right)


def adjust(name, merged):
    if name == 'gateway50.py':
        return merged.replace('self.lifetime.release_standby(engine.base.clear_queue)',
                              'self.lifetime.release_standby()')
    if name == 'test_latency50.py':
        return merged.replace("patch.object(gw, 'QwenConnection', return_value=link)",
                              "patch('realtime_models.QwenConnection', return_value=link)")
    if name != 'session_lifecycle.py':
        return e6.adjust(name, merged)

    i, j = merged.index('class StandbyBinding:'), merged.index('class SessionLifetime:')
    merged = merged[:i] + 'from retiring_media import StandbyBinding\n\n\n' + merged[j:]
    merged = merged.replace('if not media.release():', 'if media.release() is not True:')
    merged = merged.replace('release_standby(self, clear_queue)', 'release_standby(self)')
    merged = merged.replace('and owner.player and', 'and owner.media is not None and')
    merged = merged.replace('        binding = StandbyBinding(owner)', '''        try:
            binding = StandbyBinding(owner)
        except (ValueError, AttributeError):
            return False''')

    i = merged.index('        await self._close_once(STANDBY_RELEASED')
    j = merged.index('    def _late_result', i)
    merged = merged[:i] + '''        if self.closing.task is not None:
            return False
        await self.closing.run(owner, lambda: self._cleanup(owner, STANDBY_RELEASED, binding))
        return True

    async def close(self, code):
        owner = self.session
        if code == STANDBY_RELEASED:
            code = 1000
        await self.closing.run(owner, lambda: self._cleanup(owner, code, None))

''' + merged[j:]
    merged = merged.replace('_cleanup(self, s, code, clear_queue, binding)',
                            '_cleanup(self, s, code, binding)')
    merged = merged.replace('        stopped = not media.player',
                            '        target = binding if binding is not None else s.media\n        stopped = not media.player')
    merged = merged.replace('not media.player or await self._step("player_stop", lambda: self._stop_player(media, clear_queue), 9)',
                            'target is None or await self._step("player_stop", lambda: self._stop_player(target), 9)')
    merged = merged.replace('if stopped and closed and', 'if closed and')
    merged = merged.replace('self._release_media(media, clear_queue)', 'self._release_media(media, target, stopped)')
    merged = merged.replace('            worker = getattr(media.player, "_HumanPlayer__thread", None)\n', '')
    merged = merged.replace('not media.player or (worker and worker.is_alive())', 'not stopped')
    merged = merged.replace('and not binding.current(s):', 'and not binding.current(s, released=True):')
    i = merged.index('    async def _release_media(self, s, clear_queue):')
    return merged[:i] + '''    async def _release_media(self, s, target, stopped):
        if s.pc:
            from rtc_transport import release_peer
            release_peer(s.pc, getattr(s, "video_preparation", None), getattr(s, "performance", None))
        if target is not None and (not stopped or target.release() is not True):
            self.counts["media_release_deferred"] += 1
            return False
        self.media_released = True
        return True

    async def _stop_player(self, media):
        if await media.stop() is not True:
            self.counts["render_join_timeouts"] += 1
            return False
        return True
'''


def prepare_extra(gate):
    e6.prepare_extra(gate)
    fixture = gate/'test_standby_owner.py'
    # Keep the real loopback and swap assertions. Only the import moved.
    updated = fixture.read_text('utf8').replace('fixtures.gw.XiaolinPlayer(producer)',
                                                'fixtures.live.XiaolinPlayer(producer)')
    if sha256(updated.encode()).hexdigest() != EXPECTED[fixture.name]:
        raise ValueError('Unexpected handoff fixture')
    fixture.write_bytes(updated.encode())
    for source, dest in (('retiring_media.py', 'retiring_media.py'), ('handoff_probe.py', 'test_handoff.py')):
        data = Path(__file__).with_name(source).read_bytes()
        if sha256(data.replace(b'\r\n', b'\n')).hexdigest() != EXPECTED[source]:
            raise ValueError('Unreviewed rehearsal adapter')
        (gate/dest).write_bytes(data)
