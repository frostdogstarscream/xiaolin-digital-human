import concurrent.futures
import socket
import socketserver
import threading
import unittest

from rtc_control_forward import ControlForward, attach


class Endpoint:
    def __init__(self, sock):
        self.sock = sock
        self.closed = 0
        self.fd_requested = False

    def fileno(self):
        self.fd_requested = True
        raise AssertionError("The SSH channel must never enter select")

    def recv(self, size):
        return self.sock.recv(size)

    def sendall(self, data):
        self.sock.sendall(data)

    def close(self):
        self.closed += 1
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class Client:
    def __init__(self):
        self.pairs = []
        self.opened = threading.Condition()
        self.active = True
        self.events = []

    def is_active(self):
        return self.active

    def get_transport(self):
        return self

    def open_channel(self, name, dest, origin):
        self.events.append((name, dest))
        a, b = socket.socketpair()
        a.settimeout(5)
        b.settimeout(5)
        ep = Endpoint(a)
        with self.opened:
            self.pairs.append((ep, b))
            self.opened.notify_all()
        return ep


def read_exact(sock, count):
    data = bytearray()
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise EOFError()
        data.extend(chunk)
    return data


class ControlTests(unittest.TestCase):
    def test_closed_client(self):
        client = Client()
        client.active = False
        bridge = ControlForward(client)
        with self.assertRaises(ConnectionError):
            bridge.serve(None)
        self.assertEqual(bridge.snapshot()["opening_failed"], 1)
        self.assertFalse(client.events)

    def test_same_payload_either_side_can_close(self):
        for initiator in ("web", "peer"):
            with self.subTest(side=initiator):
                client = Client()
                bridge = ControlForward(client)
                local, web = socket.socketpair()
                web.settimeout(6)
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool, web, local:
                    handler = pool.submit(bridge.serve, local)
                    web.sendall(b"ready")
                    for _ in range(300):
                        if client.pairs or handler.done():
                            break
                        threading.Event().wait(0.01)
                    if handler.done():
                        handler.result()
                    ep, peer = client.pairs[0]
                    with peer:
                        self.assertEqual(read_exact(peer, 5), b"ready")
                        data = bytes(range(256)) * 1003
                        incoming = pool.submit(read_exact, peer, len(data))
                        web.sendall(data)
                        self.assertEqual(data, incoming.result(timeout=6))
                        outgoing = pool.submit(read_exact, web, len(data))
                        peer.sendall(data[::-1])
                        self.assertEqual(data[::-1], outgoing.result(timeout=6))
                        (web if initiator == "web" else peer).close()
                        handler.result(timeout=6)
                    self.assertFalse(ep.fd_requested)
                    self.assertEqual(ep.closed, 1)
                    self.assertEqual(client.events, [("direct-tcpip", ("127.0.0.1", 6445))])
                    s = bridge.snapshot()
                    self.assertEqual((s["active"], s["pending"], s["closed"]), (0, 0, 1))
                    self.assertEqual((s["upstream"], s["downstream"]), (len(data) + 5, len(data)))

    def test_concurrent_close_keeps_client_alive(self):
        client = Client()
        scope = dict(c=client)
        control = attach(scope)
        with socketserver.ThreadingTCPServer(("127.0.0.1", 0), scope["Forward"]) as srv:
            thread = threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            try:
                for _ in range(16):
                    with socket.create_connection(srv.server_address, timeout=5) as c:
                        c.sendall(b"probe")
                # TCP connect can return while the last connection is still
                # queued in the OS. Do not stop accept() before all clients
                # have reached open_channel. No handler is held open here.
                with client.opened:
                    self.assertTrue(client.opened.wait_for(lambda: len(client.pairs) >= 16, timeout=5),
                                    "control server did not accept every client")
            finally:
                srv.shutdown()
                thread.join(timeout=3)
        self.assertEqual(len(client.pairs), 16)
        for ep, peer in client.pairs:
            with peer:
                self.assertFalse(ep.fd_requested)
                self.assertEqual(ep.closed, 1)
                self.assertEqual(read_exact(peer, 5), b"probe")
        s = control.snapshot()
        self.assertEqual((s["opened"], s["closed"], s["active"], s["pending"]), (16, 16, 0, 0))
        self.assertTrue(client.active)
