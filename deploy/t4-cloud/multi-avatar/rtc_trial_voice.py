"""Collect only bounded scalar diagnostics from one isolated trial after disconnect."""
from collections import deque
import json
from pathlib import Path
import re


VOICE_COUNTS = frozenset("""
    opened closed background_errors provider_close_errors asr_failed
    provider_reply_failed provider_internal_error provider_failed_before_audio
    wake_link_reused wake_asr_retry wake_asr_retry_ok wake_recheck
    pause_waited pause_checked early_voice_end post_stop_inputs
    pause_probe_normal pause_probe_hold pause_probe_complete pause_probe_fallback
    pause_probe_timeout pause_probe_empty pause_probe_unknown
    wake_probe_started wake_probe_empty wake_probe_miss wake_probe_match
    wake_probe_late wake_probe_error wake_probe_retry wake_probe_retry_hit
    pause_protected pause_released pause_deferred pause_joined pause_margin_enabled pause_early_enabled
    pause_grace_enabled
""".split())
VOICE_FIELDS = frozenset("""
    vad_ms loop_lag_ms stop_queue_ms created_arrival_ms created_queue_ms
    pcm_arrival_ms pcm_queue_ms signal_to_pcm_ms elapsed_ms stop_to_play_ms
    pcm_to_play_ms play_notice_to_sound_ms tail_to_stop_ms tail_to_first_sound_ms
    tail_to_reply_ms mic_packet_ms mic_interval_p95_ms mic_interval_max_ms
    endpoint_asr_ms endpoint_input_ms endpoint_release_ms endpoint_holds
    endpoint_resumes endpoint_silence_ms first_chunk_ms tool_args_at_ms
    endpoint_probes endpoint_expired endpoint_cancelled endpoint_late_resumes
    endpoint_probe_start_ms endpoint_probe_peak_ms endpoint_hold_peak_ms
    endpoint_grace_entries endpoint_grace_resumes endpoint_grace_peak_ms
    endpoint_grace_normal endpoint_grace_holds endpoint_grace_other endpoint_grace_pending
    endpoint_unfinished endpoint_timed_out endpoint_failed endpoint_pending_peak_ms
    audio_clock_ms clock_delta_ms stop_to_pcm_ms resume_at_ms
    input_wait_ms lookahead_ms infer_batch_ms compose_push_ms rtc_queue_ms
""".split())
VOICE_STAGES = frozenset("""
    first_pcm failed provider_error interrupted interrupted_voice cancelled disconnected stopped
    superseded retired completed playing browser timeout waiting closed empty
""".split())
VOICE_PATHS = frozenset(("normal", "complete", "hold", "fallback", "timeout", "defer", "pass"))
VOICE_LIMIT = 128


def voice_snapshot(directory, release, health):
    """No transcript, content, raw ID, filename or free-form error may leave the host."""
    if not isinstance(release, str) or not re.fullmatch(r"[0-9a-f]{12}", release):
        raise ValueError("Missing isolated release")
    state = Path(directory)
    lifecycle = health.get("lifecycle") or {}
    counts = {name: value for name, value in lifecycle.items()
              if name in VOICE_COUNTS and type(value) is int and 0 <= value <= 10**8}
    turns = {}
    metrics = dict(lifecycle=counts, rows=[], invalid=0, overflow=False, duplicate=0)
    for area in ("timing", "validation-timing"):
        folder = state / area
        if not folder.is_dir() or folder.is_symlink():
            continue
        for source in ("requests", "playback", "browser"):
            path = folder / (source + ".jsonl")
            if not path.is_file() or path.is_symlink():
                continue
            with path.open("rb") as f:
                tail = deque(maxlen=VOICE_LIMIT)
                for line in f:
                    if len(tail) == VOICE_LIMIT:
                        metrics["overflow"] = True
                    if len(line) <= 65536:
                        tail.append(line)
                    else:
                        metrics["invalid"] += 1
            for line in tail:
                try:
                    row = json.loads(line)
                except (UnicodeError, ValueError, RecursionError):
                    metrics["invalid"] += 1
                    continue
                if (not isinstance(row, dict) or row.get("release_id") != release or
                        row.get("source") != "voice"):
                    continue
                key = row.get("turn_id")
                if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", key):
                    metrics["invalid"] += 1
                    continue
                if (area, key) not in turns:
                    if len(turns) >= VOICE_LIMIT:
                        metrics["overflow"] = True
                        continue
                    turns[area, key] = dict(index=len(turns)+1)
                item = turns[area, key]
                if source in item:
                    metrics["duplicate"] += 1
                    continue
                phase = row.get("phase")
                item[source] = phase if isinstance(phase, str) and phase in VOICE_STAGES else "other"
                path_name = row.get("endpoint_path")
                if isinstance(path_name, str) and path_name in VOICE_PATHS:
                    item["endpoint_path"] = path_name
                for field, value in row.items():
                    if field in VOICE_FIELDS and type(value) in (int, float) and -5000 <= value <= 120000:
                        item.setdefault(field, value)
    metrics["rows"] = list(turns.values())
    return metrics


def export_voice(tables, run, attempt):
    """Keep the server index distinct from browser observations and interrupted replies."""
    def number(v):
        if type(v) in (float, int) and -5000 <= v <= 10**9:
            return v

    stats = attempt.get("stats") or {}
    voice = stats.get("voice") or {}
    if voice:
        counters = {name: number(value) for name, value in voice.get("lifecycle", {}).items()
                    if name in VOICE_COUNTS}
        tables.setdefault("lifecycle", []).append(dict(
            run=run, invalid=number(voice.get("invalid")), duplicate=number(voice.get("duplicate")),
            overflow=voice.get("overflow") is True, pause_guard=stats.get("pause_switch") is True,
            **counters))
        for row in voice.get("rows", [])[:VOICE_LIMIT]:
            fields = {k: number(v) for k, v in row.items() if k in VOICE_FIELDS}
            for name in ("requests", "playback", "browser", "endpoint_path"):
                value = row.get(name)
                choices = VOICE_PATHS if name == "endpoint_path" else VOICE_STAGES
                if isinstance(value, str):
                    fields[name] = value if value in choices else "other"
            tables.setdefault("voice", []).append(dict(run=run, server_index=number(row.get("index")), **fields))
    result = attempt.get("result") or {}
    for i, check in enumerate(result.get("idleChecks") or [], 1):
        values = {k: number(check.get(k)) for k in ("seconds", "decoded", "freezes", "dropped", "lost")}
        tables.setdefault("idle", []).append(dict(run=run, interval=i, **values))
    values = {"start_to_notice_ms": result.get("interruptMs"),
              "residual_ms": (result.get("probe") or {}).get("residualMs"),
              "follow_delay_ms": result.get("clipDelaysMs"), "follow_first_ms": result.get("afterStopMs")}
    count = max(len(v or []) for v in values.values())
    for i in range(count):
        # A partial array doesn't tell us *which* event went missing.
        aligned = {k: number(v[i]) for k,v in values.items() if v and len(v) == count}
        tables.setdefault("interrupt", []).append(dict(run=run, interruption=i+1, **aligned))
    if result and (count or result.get("shortInputs") or result.get("omittedPrefix") is not None):
        tables.setdefault("voice_checks", []).append(dict(
            run=run, short_inputs=len(result.get("shortInputs") or []),
            omitted_prefix=number(result.get("omittedPrefix")),
            **{k+"_count": len(v) for k,v in values.items() if v is not None}))
