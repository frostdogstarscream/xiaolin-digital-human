"""Validation-only HTTPS forwarding. Keep browser media on its selected ICE route.

The Paramiko channel is a byte stream here. Calling select() on it creates a
separate Windows notification socket. Never use that descriptor from a worker.
"""

from dataclasses import dataclass, asdict
import select
import socket
import socketserver
from threading import Lock, Thread


@dataclass
class Counts:
    opened: int = 0
    closed: int = 0
    upstream: int = 0
    downstream: int = 0
    opening_failed: int = 0
    io_failed: int = 0
    active: int = 0
    pending: int = 0


class ControlForward:
    """A foreground harness owns one of these per group. No persistent secrets."""

    def __init__(self, client):
        self._client = client
        self._counts = Counts()
        self._lock = Lock()

    def record(self, **changes):
        with self._lock:
            for key, value in changes.items():
                setattr(self._counts, key, getattr(self._counts, key) + value)

    def snapshot(self):
        with self._lock:
            return asdict(self._counts)

    def handler(self):
        bridge = self

        class ForwardLoopback(socketserver.BaseRequestHandler):
            def handle(self):
                bridge.serve(self.request)

        return ForwardLoopback

    def serve(self, browser):
        peer = None
        try:
            transport = self._client.get_transport()
            if transport is None or not transport.is_active():
                raise ConnectionError("Control connection no longer active")
            peer = transport.open_channel(
                "direct-tcpip", ("127.0.0.1", 6445), browser.getpeername()
            )
            if peer is None:
                raise ConnectionError("No control stream")
        except Exception:
            self.record(opening_failed=1)
            raise
        self.record(opened=1, active=1)
        closing = Lock()
        closed = False

        def stop():
            nonlocal closed
            with closing:
                if closed:
                    return
                closed = True
            try:
                browser.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                peer.close()
            except (OSError, EOFError):
                self.record(io_failed=1)

        def pump(source, sink, direction):
            count = 0
            try:
                while True:
                    # shutdown() can leave a blocking local recv pending on Windows.
                    # Only the OS socket can enter select; the SSH reader uses recv().
                    if source is browser:
                        with closing:
                            if closed:
                                break
                        if not select.select([browser], [], [], 0.15)[0]:
                            continue
                    data = source.recv(65536)
                    if not data:
                        break
                    sink.sendall(data)
                    count += len(data)
            except (OSError, EOFError):
                with closing:
                    if not closed:
                        self.record(io_failed=1)
            finally:
                self.record(**{direction: count})
                stop()

        receive = Thread(
            target=pump, args=(peer, browser, "downstream"), name="rtc-control-return", daemon=True
        )
        try:
            receive.start()
            pump(browser, peer, "upstream")
        finally:
            stop()
            if receive.ident is not None:
                receive.join(timeout=5)
                if receive.is_alive():
                    self.record(pending=1)
            self.record(closed=1, active=-1)


def attach(scope):
    """Called after the authorized controller has assigned its existing client."""
    bridge = ControlForward(scope["c"])
    scope["Forward"] = bridge.handler()
    return bridge
