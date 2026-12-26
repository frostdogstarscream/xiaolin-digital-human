import socket
import socketserver
import threading
import unittest
from unittest.mock import patch

from rtc_trial_listener import serving


class Recorder(socketserver.ThreadingTCPServer):
    def __init__(self):
        self.running = threading.Event()
        self.stopped = threading.Event()
        self.events = []
        super().__init__(("127.0.0.1", 0), socketserver.BaseRequestHandler)

    def service_actions(self):
        self.running.set()

    def serve_forever(self, **kwargs):
        try:
            super().serve_forever(**kwargs)
        finally:
            self.events.append("exited")
            self.stopped.set()

    def server_close(self):
        self.events.append("closed")
        super().server_close()


class ListenerTests(unittest.TestCase):
    def assert_released(self, server):
        self.assertEqual(server.events, ["exited", "closed"])
        self.assertTrue(server.stopped.is_set())
        self.assertEqual(server.fileno(), -1)
        with socket.socket() as test:
            test.bind(server.server_address)

    def test_disconnect_then_broken_exit_pipe(self):
        server = Recorder()
        with self.assertRaises(BrokenPipeError) as exc:
            with serving(server):
                self.assertTrue(server.running.wait(2))
                try:
                    raise ConnectionResetError("before ready")
                finally:
                    raise BrokenPipeError("exit")
        self.assertIsInstance(exc.exception.__context__, ConnectionResetError)
        self.assert_released(server)

    def test_exit_before_ready(self):
        server = Recorder()
        with self.assertRaisesRegex(RuntimeError, "not ready"):
            with serving(server):
                raise RuntimeError("not ready")
        self.assert_released(server)

    def test_worker_failure(self):
        server = Recorder()
        with patch.object(server, "service_actions", side_effect=OSError("listener error")):
            with self.assertRaisesRegex(RuntimeError, "listener failed") as exc:
                with serving(server):
                    self.assertTrue(server.stopped.wait(2))
            self.assertIsInstance(exc.exception.__cause__, OSError)
        self.assert_released(server)

    def test_no_worker_started(self):
        server = Recorder()
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("start failed")):
            with self.assertRaisesRegex(RuntimeError, "start failed"):
                with serving(server):
                    self.fail("no worker")
        self.assertEqual(server.events, ["closed"])
        self.assertEqual(server.fileno(), -1)


if __name__ == "__main__":
    unittest.main()
