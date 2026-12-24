import errno
import types
import unittest

import rtc_opus_compat as compat


def fake_av(broken=False):
    class LibError(Exception):
        def __init__(self, code, message, filename=None, log=None):
            self.log = log
            if filename is None:
                super().__init__(code, message)
            else:
                super().__init__(code, message, filename)

    class Again(LibError, BlockingIOError):
        log = None

    def check(code):
        if broken and "__init__" in Again.__dict__:
            raise Again(-code, "changed")
        raise Again(-code, "retry")

    error = types.SimpleNamespace(err_check=check, FFmpegError=LibError, BlockingIOError=Again)
    return types.SimpleNamespace(error=error, __version__="16.1.0")


class OpusCompatibility(unittest.TestCase):
    def setUp(self):
        self.av = fake_av()
        self.rtc = types.SimpleNamespace(__version__="1.14.0")
        self.cls = self.av.error.BlockingIOError
        self.original = self.cls.__init__

    def apply(self, trial=True):
        return compat.install(self.av, self.rtc, validation=trial)

    def test_opt_in_only(self):
        for flag in (False, None, 1, "1"):
            self.assertFalse(self.apply(flag))
        self.assertIs(self.cls.__init__, self.original)

    def test_versions(self):
        for self.av.__version__ in ("16.1.0-dev", "17.1.0", "16.0.1"):
            self.assertFalse(self.apply())
        self.av.__version__ = "16.1.0"
        self.rtc.__version__ = "1.15.0"
        self.assertFalse(self.apply())
        self.assertIs(self.cls.__init__, self.original)

    def test_original_constructor_checked(self):
        self.cls.__init__ = BlockingIOError.__init__
        self.assertFalse(self.apply())
        self.assertIs(self.cls.__init__, BlockingIOError.__init__)

    def test_identity_and_single_install(self):
        before = compat._identity(self.av)
        self.assertTrue(self.apply())
        self.assertEqual(before, compat._identity(self.av))
        self.assertFalse(self.apply())
        self.assertIs(self.av.error.FFmpegError.__init__, self.original)

    def test_incompatible_new_behavior_restores_constructor(self):
        self.av = fake_av(True)
        with self.assertRaises(RuntimeError):
            self.apply()
        self.assertNotIn("__init__", self.av.error.BlockingIOError.__dict__)

    def test_subtypes_and_metadata_never_use_shortcut(self):
        class Child(self.cls):
            pass
        self.assertTrue(self.apply())
        examples = [(Child, errno.EAGAIN, "retry", None, None),
                    (self.cls, errno.EAGAIN, "retry", "a", None),
                    (self.cls, errno.EAGAIN, "retry", None, (1, "b")),
                    (self.cls, errno.EINTR, "other", None, None),
                    (self.cls, errno.EAGAIN, b"raw", None, None)]
        for cls, code, value, name, log in examples:
            obj = cls(code, value, name, log)
            self.assertIn("log", obj.__dict__)
            self.assertEqual((obj.errno, obj.strerror, obj.filename, obj.log),
                             (code, value, name, log))
