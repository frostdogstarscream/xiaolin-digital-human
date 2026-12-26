"""Bound the lifetime of one new, private Windows WebRTC lab trial.

The worker blocks on one byte before importing the media stack. Only its own
descendants enter the unnamed job. No search or termination by port/name/PID.
"""
import contextlib
import json
import re
import subprocess
import sys
import time

STAGES = ('boot', 'material', 'offer', 'decoder', 'answer', 'ice', 'route',
          'media', 'clock', 'close', 'released', 'written')
MARKER = re.compile(rb'rtc-progress ([a-z]{2,10}) (-1|[0-9]{1,3}) ([0-9]{1,6})\r?\n')


class Milestones(dict):
    """Forward only a known phase, sample number and elapsed milliseconds."""
    def __init__(self, output, clock=time.monotonic):
        super().__init__()
        self._output = output
        self._clock = clock
        self._start = clock()
        self['stage'] = 'boot'

    def __setitem__(self, name, value):
        if name == 'stage':
            sample = self.get('sample', -1)
            if value not in STAGES or type(sample) is not int or not -1 <= sample < 1000:
                raise ValueError('Unregistered progress')
            elapsed = round((self._clock() - self._start) * 1000)
            self._output.write(f'rtc-progress {value} {sample} {elapsed}\n'.encode('ascii'))
            self._output.flush()
        super().__setitem__(name, value)


def start():
    if sys.stdin.buffer.read(1) != b'1':
        raise RuntimeError('Missing trial owner')
    return Milestones(sys.stderr.buffer)


def progress(stderr):
    events, noise = [], 0
    for line in stderr.splitlines(keepends=True):
        m = MARKER.fullmatch(line)
        if m is not None and len(events) < 512:
            stage = m[1].decode('ascii')
            sample, ms = int(m[2]), int(m[3])
            valid = (stage in STAGES and
                     (not events and stage == 'boot' and sample == -1 or
                      events and stage != 'boot' and ms >= events[-1]['elapsed_ms']
                      and sample >= events[-1]['sample']))
            if valid:
                events.append(dict(stage=stage, sample=sample, elapsed_ms=ms))
                continue
        noise += len(line)
    return events, noise


@contextlib.contextmanager
def _trial_job(process):
    """Claim the exact child using the still-open handle owned by Popen."""
    import ctypes as ct
    from ctypes import wintypes as w

    class BasicLimits(ct.Structure):
        _fields_ = [
            ('process_time', ct.c_int64), ('job_time', ct.c_int64), ('flags', w.DWORD),
            ('working_min', ct.c_size_t), ('working_max', ct.c_size_t), ('process_limit', w.DWORD),
            ('affinity', ct.c_size_t), ('priority', w.DWORD), ('scheduling', w.DWORD)
        ]

    class Limits(ct.Structure):
        _fields_ = [('basic', BasicLimits), ('io_counters', ct.c_uint64 * 6),
                    ('memory_limits_peaks', ct.c_size_t * 4)]

    kernel = ct.WinDLL('kernel32', use_last_error=True)

    def api(name, result, *args):
        fn = getattr(kernel, name)
        fn.argtypes = args
        fn.restype = result
        return fn

    create = api('CreateJobObjectW', w.HANDLE, w.LPVOID, w.LPCWSTR)
    install = api('SetInformationJobObject', w.BOOL, w.HANDLE, ct.c_int, w.LPVOID, w.DWORD)
    assign = api('AssignProcessToJobObject', w.BOOL, w.HANDLE, w.HANDLE)
    close = api('CloseHandle', w.BOOL, w.HANDLE)
    job = create(None, None)
    if not job:
        raise ct.WinError(ct.get_last_error())
    try:
        limits = Limits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not install(job, 9, ct.byref(limits), ct.sizeof(limits)):
            raise ct.WinError(ct.get_last_error())
        if not assign(job, int(process._handle)):
            raise ct.WinError(ct.get_last_error())
        yield
    finally:
        if not close(job):
            raise ct.WinError(ct.get_last_error())


def capture(command, *, cwd, timeout=90):
    """Return JSON and a separate bounded stage trail. Never accept a partial run."""
    if sys.platform != 'win32' or not 0 < timeout <= 180:
        raise ValueError('Bounded Windows trial required')
    timed_out = False
    with subprocess.Popen(command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as child:
        try:
            with _trial_job(child):
                try:
                    out, err = child.communicate(b'1', timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
            if timed_out:
                # The job has already closed; no grandchild can keep a pipe open.
                out, err = child.communicate(timeout=5)
        finally:
            # Setup failures cannot leave a child waiting for the ownership byte.
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
    events, noise = progress(err)
    code = child.returncode
    if timed_out:
        data, code = dict(stage='watchdog'), 124
    else:
        try:
            data = json.loads(out)
            if not isinstance(data, dict):
                raise ValueError('Expected object')
        except (ValueError, UnicodeError):
            data, code = dict(stage='invalid_output'), 1
        if not code and (not events or events[-1]['stage'] != 'written' or noise):
            data, code = dict(stage='unconfirmed_exit'), 1
    return dict(data=data, rc=code, milestones=events, stderr=noise)
