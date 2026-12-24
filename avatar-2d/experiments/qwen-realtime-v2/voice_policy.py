"""Map deployment settings to the role-independent voice session API.

Read packet format once when the socket opens. Evaluate recovery options at
the command boundary so a disabled feature never changes the live PCM path.
"""

from dataclasses import dataclass
import os

from role_profiles import MODEL
from voice_engine import VoicePolicy


@dataclass(frozen=True)
class CommandPolicy:
    use_catalog: bool = False
    direct_questions: bool = False
    verify_followup: bool = False
    renew_after_stop: bool = False


def capture_policy(settings, studio, avatars, native, env=None):
    env = os.environ if env is None else env
    studio = studio and settings.get("avatar_id") == "peizong"
    short_packets = (
        studio
        or (native and env.get("XIAOLIN_SEED_MIC_MS") == "20")
        or (avatars == ("xiaolin",) and settings.get("model") == MODEL and env.get("XIAOLIN_MIC_MS") == "20")
    )
    return VoicePolicy(
        guarded_commands=studio and env.get("PEIZONG_GUARDED_STOP", "1") == "1",
        streaming_pause_guard=studio and env.get("PEIZONG_STREAMING_PAUSE_GUARD", "1") == "1",
        packet_ms=20 if short_packets else 40,
        early_wake=env.get("XIAOLIN_SEED_WAKE") == "1",
        probe_duplex_stop=env.get("XIAOLIN_SEED_STOP") == "1",
    )


def command_policy(guarded, role, env=None):
    if not guarded or role != "peizong":
        return CommandPolicy()
    env = os.environ if env is None else env
    return CommandPolicy(
        use_catalog=True,
        direct_questions=env.get("PEIZONG_DIRECT_QUESTIONS", "1") == "1",
        verify_followup=env.get("PEIZONG_VERIFY_FOLLOWUP", "1") == "1",
        renew_after_stop=env.get("PEIZONG_RENEW_AFTER_STOP", "1") == "1",
    )
