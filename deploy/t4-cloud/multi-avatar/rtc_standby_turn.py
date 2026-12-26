"""Isolated trials only. Count WebRTC's own TURN handshake separately."""
from hashlib import sha256


RELAY = '''
import ipaddress as _trial_ip
_trial_endpoint = os.environ["XIAOLIN_TURN_HOST"]
_trial_port = int(os.environ.get("XIAOLIN_TURN_PORT", "3478"))
if (os.environ.get("AVATAR_MEDIA_RELAY_ONLY") != _trial_endpoint or
        str(_trial_ip.IPv4Address(_trial_endpoint)) != _trial_endpoint or
        not _trial_ip.IPv4Address(_trial_endpoint).is_global or _trial_port != 3478 or
        os.environ.get("PEIZONG_LOCAL_TURN") != "1"):
    raise RuntimeError("Expected the pinned, existing media relay")
_trial_media = {"turn": 0}

def _trial_relay(sock, address):
    if (sock.family != _trial_socket.AF_INET or sock.type != _trial_socket.SOCK_STREAM or
            address != (_trial_endpoint, _trial_port)):
        return False
    turn = getattr(sys.modules.get("aioice.turn"), "create_turn_endpoint", None)
    ice = getattr(sys.modules.get("aioice.ice"), "relayed_candidate", None)
    if turn is None or ice is None:
        return False
    frame = sys._getframe(1)
    try:
        for _ in range(12):
            if frame is None:
                break
            if frame.f_code is getattr(turn, "__code__", None):
                return (frame.f_back is not None and frame.f_back.f_code is
                        getattr(ice, "__code__", None))
            frame = frame.f_back
        return False
    finally:
        del frame

'''


def seal(fixture, digest):
    """Only wrap a registered, already isolated fixture, never a normal gateway."""
    if type(fixture) is not bytes or sha256(fixture).hexdigest() != digest:
        raise ValueError("Unexpected prior fixture")
    source = fixture.decode("utf8")
    guard = "def _standby_audit(event, args):"
    if any(source.count(s) != 1 for s in (
            guard, 'sys.addaudithook(_standby_audit)', 'QwenConnection.connect = _standby_reject',
            'SeedConnection.connect = _standby_reject', 'os.environ.get("AVATAR_STANDBY_FIXTURE") != os.environ.get("MULTI_AVATAR_RELEASE_ID")',
            '        _standby_counts["external"] += 1', 'standby_fixture=dict(_standby_counts),')):
        raise ValueError("Missing isolation")
    if '_trial_relay' in source:
        raise ValueError("Already patched")
    source = source.replace(guard, RELAY + guard)
    mark = '        _standby_counts["external"] += 1'
    source = source.replace(mark, '''        if _trial_relay(sock, address):
            _trial_media["turn"] += 1
            return
''' + mark)
    source = source.replace('standby_fixture=dict(_standby_counts),',
                            'standby_fixture=dict(_standby_counts), relay_dials=_trial_media["turn"],')
    compile(source, 'isolated-media-gateway', 'exec')
    return source.encode("utf8")

# Digests of the four independent media fixtures. The original series
# retains its own manifest and cannot use these receipts.
PINNED = {
    "N": "e43e792be58dc8d54524d3b0a7f50cd98c70518c098f307f4b737d4d1da667bb",
    "G": "b3bc695526c115851710f841e1ab60e81cedba9594e232546cb08de78c0a7b93",
    "A": "9703484d05d01b10224410da10ee88c05c722c616de4d5f046a5c1898df95c98",
    "B": "a13349a6dd86ec18abd591e53bf4aaee6de1382071ef0aa80ebfd78a4db71538",
}


def confirm(start, pre, post, variant, legacy):
    if 'turn_mode' not in start:
        if (start['fixture'] != legacy or
                any('relay_dials' in s or 'relay_pin' in s for s in (pre, post))):
            raise ValueError('fixture')
        return {}
    if (start['turn_mode'] != 'media-only' or start['fixture'] != PINNED[variant]
            or not all(s['relay_pin'] is True and type(s['relay_dials']) is int for s in (pre, post))
            or pre['relay_dials'] != 0 or not 0 <= post['relay_dials'] <= 64):
        raise ValueError('fixture')
    return {'turn_tcp_attempts': post['relay_dials']}
