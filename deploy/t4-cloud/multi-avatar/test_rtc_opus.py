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


class TrialWiring(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from rtc_opus_binding import OpusTrial
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(AVATAR_RTC_OPUS="guard", MULTI_AVATAR_RELEASE_ID="112233aabbff",
                        AVATAR_RTC_TRIAL="b3", AVATAR_RTC_SLICE="1",
                        QWEN_DEMO_PORT="8792", QWEN_DEMO_ORIGIN="https://127.0.0.1:6445")
        self.flag = self.root / ".validating"
        self.flag.write_text("112233aabbff")
        self.trial = OpusTrial()

    def test_must_be_unactivated_and_local(self):
        from rtc_opus_binding import opus_mode
        for key in self.env:
            broken = self.env.copy()
            broken.pop(key)
            self.assertIsNone(opus_mode(self.root, broken))
        self.assertEqual(opus_mode(self.root, self.env), "guard")
        for env in [dict(QWEN_DEMO_PORT="6444"), dict(AVATAR_RTC_RAM_TRACE="0"),
                    dict(QWEN_DEMO_ORIGIN="https://remote:6445"),
                    dict(AVATAR_RTC_OPUS="1")]:
            self.assertIsNone(opus_mode(self.root, {**self.env, **env}))
        (self.root / "activated.json").write_text("{}")
        self.assertIsNone(opus_mode(self.root, self.env))

    def test_unrequested_path_needs_no_libraries(self):
        self.assertIsNone(self.trial.start(self.root, {}, False))
        with self.assertRaises(RuntimeError):
            self.trial.start(self.root, self.env, 1)
        self.flag.write_text("ffffffffffff")
        with self.assertRaises(RuntimeError):
            self.trial.start(self.root, self.env, True)

    def test_worker_cannot_switch_or_silently_lose_guard(self):
        from unittest.mock import patch
        av = fake_av()
        modules = {"aiortc": types.SimpleNamespace(__version__="1.14.0"), "av": av}
        with patch.dict("sys.modules", modules):
            self.assertEqual(self.trial.start(self.root, self.env, True), 1)
            self.assertEqual(self.trial.start(self.root, self.env, True), 1)
            with self.assertRaises(RuntimeError):
                self.trial.start(self.root, dict(self.env, AVATAR_RTC_OPUS="control"), True)
            del av.error.BlockingIOError.__init__
            with self.assertRaises(RuntimeError):
                self.trial.start(self.root, self.env, True)

    def test_confirm_control(self):
        from unittest.mock import patch
        modules = {"aiortc": types.SimpleNamespace(__version__="1.14.0"), "av": fake_av()}
        with patch.dict("sys.modules", modules):
            self.assertEqual(self.trial.start(self.root, dict(self.env, AVATAR_RTC_OPUS="control"), True), 0)

    def test_reject_unexpected_parent(self):
        from rtc_opus_trial import instrument, package
        with self.assertRaises(ValueError):
            instrument(b"other")
        with self.assertRaises(ValueError):
            package(self.flag, self.root / "invalid.zip")

    def test_each_feedback_row_and_heap_mode_required(self):
        from rtc_opus_audit import verify_opus
        plan = dict(arm="B", config="b4slice", mode="ordinary", harness="a", opus_worker="guard")
        stats = dict(media=[dict(opus_arm=1)] * 4, opus_worker="guard", ram_trace=False, allocations=[])
        def result(**overrides):
            return verify_opus(plan, dict(harness="a", stats={**stats, **overrides}), "a")["opus_result"]
        self.assertEqual(result(), "guard")
        for m in [None, True, 0, "1", 2]:
            self.assertEqual(result(media=[dict(opus_arm=1),dict(opus_arm=m)]), "mismatch")
        self.assertEqual(result(media=[]), "mismatch")
        self.assertEqual(result(opus_worker="control"), "mismatch")
        self.assertEqual(result(ram_trace=True), "mismatch")
        self.assertEqual(result(allocations=[{}]), "mismatch")
        with self.assertRaises(ValueError):
            verify_opus(dict(plan, arm="A"), dict(harness="a", stats=stats), "a")
