"""Build a disposable, silent transport fixture. Do not import it in the gateway.

The model labels in retained configurations do not imply a live model. The
launcher must opt into a distinct release and a loopback-only test port. There
is no mode that passes an attempted model call through to a real provider.
"""
import ast
from hashlib import sha256


_INJECTION = '''
import socket as _trial_socket
if (os.environ.get("AVATAR_STANDBY_FIXTURE") != os.environ.get("MULTI_AVATAR_RELEASE_ID")
        or not re.fullmatch("[0-9a-f]{12}", os.environ.get("AVATAR_STANDBY_FIXTURE", ""))
        or os.environ.get("QWEN_DEMO_PORT") != "8792"
        or os.environ.get("AVATAR_RTC_TRIAL") != "b3"):
    raise RuntimeError("Not the isolated standby trial")
_standby_counts = {"version": 1, "model": 0, "external": 0}

def _standby_audit(event, args):
    if event != "socket.connect":
        return
    sock, address = args
    if sock.family not in (_trial_socket.AF_INET, _trial_socket.AF_INET6):
        return
    if sock.type != _trial_socket.SOCK_STREAM:
        return
    if address[0] not in ("127.0.0.1", "::1"):
        _standby_counts["external"] += 1
        raise PermissionError("External stream disabled for standby trial")

async def _standby_reject(*args, **kwargs):
    _standby_counts["model"] += 1
    raise RuntimeError("Model disabled for standby trial")

sys.addaudithook(_standby_audit)
QwenConnection.open_link = _standby_reject
QwenConnection.connect = _standby_reject
SeedConnection.connect = _standby_reject
ModelBinding.connect = _standby_reject
'''


def build(original, digest):
    """Require an exact, unmodified input and two unique source anchors."""
    if type(original) is not bytes or sha256(original).hexdigest() != digest:
        raise ValueError("Unexpected gateway source")
    source = original.decode('utf8')
    tree = ast.parse(source)
    imports = {n.module: n.lineno for n in tree.body if isinstance(n, ast.ImportFrom)}
    if not all(name in imports and imports[name] < imports.get('realtime_models', -1)
               for name in ('provider', 'seeduplex')):
        raise ValueError("Unexpected import order")
    bind = 'from realtime_models import ModelBinding\n'
    label = "            status='ready',\n            kiosk=kiosk.ENABLED,"
    if (source.count(bind) != 1 or source.count(label) != 1
            or '_standby_counts' in source or 'AVATAR_STANDBY_FIXTURE' in source):
        raise ValueError("Missing or reused standby hook")
    weather = '    async def _fetch_xuzhou_weather(self):\n'
    if source.count(weather) != 1:
        raise ValueError("Unexpected weather fetch")
    # Some retained kiosk pages fetch a weather icon on load. Keep this
    # unrelated request local as well, without changing the media code.
    source = source.replace(weather, weather + '        return dict(ok=False)\n')
    source = source.replace(bind, bind + _INJECTION)
    source = source.replace(label, label + '\n            standby_fixture=dict(_standby_counts),')
    compile(source, 'standby-gateway', 'exec')
    return source.encode('utf8')


def clean(snapshot):
    wanted = dict(version=1, model=0, external=0)
    return (type(snapshot) is dict and snapshot == wanted
            and all(type(v) is int for v in snapshot.values()))
