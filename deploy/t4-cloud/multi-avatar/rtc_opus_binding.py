"""Validation-only wiring, embedded after the B4.25 monitor in a sealed trial."""
from rtc_opus_compat import install


def opus_mode(root, env):
    mode = env.get("AVATAR_RTC_OPUS")
    release = env.get("MULTI_AVATAR_RELEASE_ID", "")
    if (mode not in ("control", "guard") or len(release) != 12
            or any(c not in "0123456789abcdef" for c in release)
            or env.get("AVATAR_RTC_TRIAL") != "b3" or env.get("AVATAR_RTC_SLICE") != "1"
            or env.get("AVATAR_RTC_RAM_TRACE") not in (None, "1")
            or env.get("QWEN_DEMO_PORT") != "8792"
            or env.get("QWEN_DEMO_ORIGIN") != "https://127.0.0.1:6445"):
        return None
    marker = root / ".validating"
    try:
        if (root.is_symlink() or not marker.is_file() or marker.is_symlink()
                or marker.stat().st_size > 16 or marker.read_text().strip() != release
                or (root / "activated.json").exists() or (root / "activated.json").is_symlink()):
            return None
    except (OSError, UnicodeError):
        return None
    return mode


class OpusTrial:
    def __init__(self):
        self.active = None

    def start(self, root, env, validation):
        if "AVATAR_RTC_OPUS" not in env and self.active is None:
            return None
        mode = opus_mode(root, env)
        if validation is not True or mode is None:
            raise RuntimeError("Unverified Opus worker")
        import aiortc
        import av
        if av.__version__ != "16.1.0" or aiortc.__version__ != "1.14.0":
            raise RuntimeError("Unexpected Opus versions")
        cls = av.error.BlockingIOError
        if self.active is None:
            if mode == "guard":
                if not install(av, aiortc, validation=validation):
                    raise RuntimeError("Opus guard rejected")
            elif cls.__init__ is not av.error.FFmpegError.__init__:
                raise RuntimeError("Nonstandard control")
            self.active = mode, cls.__init__
        elif self.active != (mode, cls.__init__):
            raise RuntimeError("Opus setting changed during trial")
        return int(mode == "guard")


_opus_trial = OpusTrial()
