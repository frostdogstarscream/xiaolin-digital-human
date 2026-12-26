"""Manage the lifetime of the loopback listener for an isolated RTC trial."""

from contextlib import contextmanager
from threading import Thread


@contextmanager
def serving(server):
    """Own a new socketserver instance, including its listening socket.

    A client can fail before it reports readiness. Even if writing the final
    command to the child then raises, keep the socket valid until select exits.
    This context does not start, terminate or reconnect any client.
    """
    with server:
        errors = []

        def run():
            try:
                server.serve_forever(poll_interval=0.02)
            except BaseException as exc:
                errors.append(exc)

        thread = Thread(target=run, name="rtc-trial-listener", daemon=True)
        thread.start()
        try:
            yield server
        finally:
            # shutdown() must run on a different thread from serve_forever().
            # Standard socketserver releases its shutdown event on exceptions.
            server.shutdown()
            thread.join()
        if errors:
            raise RuntimeError("trial listener failed") from errors[0]
