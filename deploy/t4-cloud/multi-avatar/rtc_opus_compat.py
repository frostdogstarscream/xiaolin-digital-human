"""Bound the PyAV 16.1 EAGAIN allocation in an isolated validation process.

Only invoke on a fresh worker, before starting any media threads. No change at
import. The production package and any process running the upstream fix keep
their own exception constructors. Discard the worker to undo the experiment.
"""
import builtins
import errno
import sys


def _identity(av):
    try:
        av.error.err_check(-errno.EAGAIN)
    except av.error.BlockingIOError as exc:
        if (type(exc) is av.error.BlockingIOError and exc.errno == errno.EAGAIN
                and type(exc.strerror) is str and exc.args == (exc.errno, exc.strerror)
                and exc.filename is None and exc.log is None):
            return type(exc), exc.args, str(exc), repr(exc)
    raise RuntimeError("Unexpected PyAV EAGAIN semantics")


def _ctor(target, original):
    def init(self, code, message, filename=None, log=None):
        # FFmpegError 16 sets strerror before OSError takes ownership. Use
        # OSError's own initializer once in the single, verified hot case.
        if (type(self) is target and type(code) is int and code == errno.EAGAIN
                and type(message) is str and filename is None and log is None):
            builtins.BlockingIOError.__init__(self, code, message)
        else:
            original(self, code, message, filename, log)
    return init


def install(av, aiortc, *, validation):
    if (validation is not True or sys.implementation.name != "cpython"
            or av.__version__ != "16.1.0" or aiortc.__version__ != "1.14.0"):
        return False
    cls = av.error.BlockingIOError
    original = av.error.FFmpegError.__init__
    if (cls.__init__ is not original
            or cls.__mro__[1:3] != (av.error.FFmpegError, builtins.BlockingIOError)):
        return False
    before = _identity(av)
    cls.__init__ = _ctor(cls, original)
    try:
        if _identity(av) != before:
            raise RuntimeError("Unexpected exception change")
    except BaseException:
        del cls.__init__
        raise
    return True
