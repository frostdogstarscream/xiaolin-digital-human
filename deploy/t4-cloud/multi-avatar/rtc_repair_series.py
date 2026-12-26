"""Reproducible local Edge / NVENC video-loss tests. No application endpoint."""
import argparse
import asyncio
import csv
import io
import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile, ZIP_DEFLATED

import rtc_lab_series as kit
from rtc_repair_lab import RepairTrial

HERE = Path(__file__).resolve().parent
LOCK = 'avatar-engine-rtc-b4132-locked.csv'
FILES = kit.BASE | {LOCK, 'rtc_lab_series.py', 'rtc_repair_lab.py', 'rtc_repair_series.py'}
PROBES = (('direct', 'clean', 'A'), ('udp', 'both', 'B'), ('tcp', 'both', 'B'),
          ('weak', 'clean', 'A'), ('weak', 'both', 'B'), ('rate_only', 'both', 'A'))
SCENES = (('direct', 'clean'), ('udp', 'both'), ('tcp', 'clean'), ('tcp', 'burst'),
          ('tcp', 'delay'), ('tcp', 'light'), ('tcp', 'both'), ('rate_only', 'both'),
          ('weak', 'clean'), ('weak', 'both'))


def plan():
    rows = []

    def add(group, pos, mode, fault, arm):
        rows.append(dict(slot=f'L{len(rows):02d}', group=str(group), position=str(pos),
                         mode=mode, fault=fault, seconds='20', arm=arm, config='slice'))

    for i, case in enumerate(PROBES, 1):
        add(0, i, *case)
    for k, pair in enumerate((*SCENES, *reversed(SCENES)), 1):
        for pos, arm in enumerate('ABBA', 1):
            add(k, pos, *pair, arm)
    return rows


def specification(study):
    if study == 'budget':
        return LOCK, FILES, plan
    if study == 'history':
        import rtc_history_lab as history
        return (history.LOCK, FILES - {LOCK} | {history.LOCK, 'rtc_history_lab.py'}, history.plan)
    if study == 'startup':
        import rtc_start_queue as startup
        return (startup.LOCK, FILES - {LOCK} | {
            startup.LOCK, 'rtc_history_lab.py', 'rtc_first_interval.py', 'rtc_start_queue.py',
            'rtc_queue_card.py', 'rtc_encode_probe.py', 'rtc_efficiency_probe.py',
            'rtc_lab_guard.py'}, startup.plan)
    if study == 'readings':
        import rtc_clock_readings as grid
        prior, files, _ = specification('speech')
        return grid.LOCK, (files - {prior}) | {grid.LOCK, 'rtc_clock_readings.py'}, grid.plan
    if study == 'speech':
        import rtc_speech_lab as speech
        return (speech.LOCK, FILES - {LOCK} | {
            speech.LOCK, 'rtc_history_lab.py', 'rtc_lab_guard.py', 'rtc_speech_lab.py',
            'rtc_speech_tap.cjs', 'rtc_speech_score.cjs'}, speech.plan)
    raise ValueError('Unknown repair study')


def register(study='budget'):
    buf = io.StringIO()
    rows = specification(study)[2]()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def pack(card, clip, dest, *, study='budget'):
    lock, files, _ = specification(study)
    root = HERE.parents[2]
    gateway = root / 'avatar-2d/experiments/qwen-realtime-v2'
    paths = {'card.mp4': card, 'year.pcm': clip, lock: root/'docs'/lock,
             'encoder50.py': gateway.parent/'presenter-50fps/encoder50.py'}
    for name in files:
        paths.setdefault(name, (gateway if name in kit.GATEWAY else HERE)/name)
    kit.check(paths[lock].read_text('utf8') == register(study), 'Wrong plan')
    pins = {name: kit.fingerprint(paths[name]) for name in sorted(paths)}
    kit.check(kit.MEDIA.items() <= pins.items(), 'Unknown calibration file')
    with ZipFile(dest, 'x', ZIP_DEFLATED, compresslevel=6) as z:
        for name in pins:
            z.write(paths[name], name)
        z.writestr('pins.json', json.dumps(pins, sort_keys=True))
    return pins


def verified(root=HERE, *, study='budget'):
    lock, files, _ = specification(study)
    pins = json.loads((root/'pins.json').read_bytes())
    kit.check(set(pins) == files and kit.MEDIA.items() <= pins.items(), 'Incomplete kit')
    kit.check((root/lock).read_text('utf8') == register(study), 'Unregistered plan')
    for name in pins:
        kit.check((root/name).is_file() and not (root/name).is_symlink()
                  and kit.fingerprint(root/name) == pins[name], 'Changed component')
    return pins


def worker(item):
    import rtc_lab
    if 'history' in item:
        from rtc_history_lab import HistoryTrial
        trial = HistoryTrial(item)
    else:
        trial = RepairTrial(item['arm'], item['mode'], item['fault'])
    args = SimpleNamespace(mode=item['mode'], arm=item['config'], duration=int(item['seconds']),
                           profile=None, fixture=None, variant=None, card=HERE/'card.mp4', clip=HERE/'year.pcm')
    debug = {}
    try:
        value = asyncio.run(rtc_lab.run(args, debug, repair=trial))
    except Exception as exc:
        import traceback
        debug.update(error=type(exc).__name__, where=[
            f'{Path(f.filename).name}#{f.lineno}' for f in traceback.extract_tb(exc.__traceback__)[-5:]])
        kit.screening(debug)
        print(json.dumps(debug, allow_nan=False), flush=True)
        return 1
    kit.screening(value)
    print(json.dumps(value, separators=(',', ':'), allow_nan=False), flush=True)
    return 0


def guarded_worker(item, debug, study):
    """Run one isolated probe. Never expose the browser payload on failure."""
    import traceback
    try:
        import rtc_lab
        if study in ('speech', 'readings'):
            from rtc_speech_lab import SpeechTrial
            if study == 'readings':
                from rtc_clock_readings import source
                trial = SpeechTrial(source(item))
            else:
                trial = SpeechTrial(item)
        elif study == 'startup':
            from rtc_start_queue import StartupTrial
            trial = StartupTrial(item)
        else:
            raise ValueError('Unregistered guarded study')
        args = SimpleNamespace(mode=item['mode'], arm=item['config'], duration=int(item['seconds']),
                               profile=None, fixture=None, variant=None, card=HERE/'card.mp4',
                               clip=HERE/'year.pcm')
        if study in ('speech', 'readings'):
            value = asyncio.run(rtc_lab.run(args, debug, repair=trial, decoded=True,
                                            clock_review=study == 'readings'))
        else:
            try:
                value = asyncio.run(rtc_lab.run(args, debug, repair=trial,
                                                sample_observer=trial.initial.sample))
            finally:
                trial.finish()
        debug['stage'] = 'released'
        if study == 'startup':
            value['startup'] = trial.analyze(args.card)
        kit.screening(value)
        encoded = json.dumps(value, separators=(',', ':'), allow_nan=False)
    except Exception as exc:
        status = dict(stage=debug['stage'], error=type(exc).__name__,
                      where=[f'{Path(f.filename).name}#{f.lineno}'
                             for f in traceback.extract_tb(exc.__traceback__)[-5:]])
        kit.screening(status)
        print(json.dumps(status, allow_nan=False), flush=True)
        return 1
    print(encoded, flush=True)
    debug['stage'] = 'written'
    return 0


def execute(slot, *, study='budget'):
    pins = verified(study=study)
    item, = (p for p in specification(study)[2]() if p['slot'] == slot)
    hardware = kit.gpu()
    start = time.time()
    if study in ('startup', 'speech', 'readings'):
        from rtc_lab_guard import capture
        trail = capture([sys.executable, '-B', '-X', 'utf8', __file__, '--study', study,
                         'worker', slot], cwd=HERE, timeout=120)
        result = dict(slot=slot, gpu=hardware, start=round(start, 3), elapsed=round(time.time()-start, 3),
                      files=pins, item=item, **trail)
        kit.screening(result)
        return result
    try:
        run = subprocess.run([sys.executable, '-B', '-X', 'utf8', __file__, '--study', study, 'worker', slot],
                             cwd=HERE, capture_output=True, timeout=90, stdin=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        data = json.loads(run.stdout)
        rc, stderr = run.returncode, len(run.stderr)
    except subprocess.TimeoutExpired:
        data, rc, stderr = dict(stage='watchdog'), 124, 0
    except (ValueError, UnicodeError):
        data, rc, stderr = dict(stage='invalid_output'), 1, len(run.stderr)
    result = dict(slot=slot, gpu=hardware, start=round(start, 3), elapsed=round(time.time()-start, 3),
                  rc=rc, stderr=stderr, data=data, files=pins, item=item)
    kit.screening(result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--study', choices=['budget', 'history', 'startup', 'speech', 'readings'], default='budget')
    subs = parser.add_subparsers(dest='action', required=True)
    packer = subs.add_parser('pack')
    for key in ('card', 'clip', 'dest'):
        packer.add_argument(key, type=Path)
    for op in ('worker', 'run'):
        sub = subs.add_parser(op)
        sub.add_argument('slot')
        if op == 'run':
            sub.add_argument('folder', type=Path)
    args = parser.parse_args()
    if args.action == 'pack':
        pack(args.card, args.clip, args.dest, study=args.study)
        return 0
    row = next((x for x in specification(args.study)[2]() if x['slot'] == args.slot), None)
    if row is None:
        parser.error('Unregistered slot for this study')
    if args.action == 'worker':
        if args.study in ('startup', 'speech', 'readings'):
            from rtc_lab_guard import start
            debug = start()
            verified(study=args.study)
            return guarded_worker(row, debug, args.study)
        verified(study=args.study)
        return worker(row)
    path = args.folder/(args.slot+'.json')
    if path.exists():
        raise FileExistsError(path.name)
    result = execute(args.slot, study=args.study)
    with path.open('x', encoding='utf8') as f:
        json.dump(result, f, separators=(',', ':'), allow_nan=False)
    return result['rc']


if __name__ == '__main__':
    sys.exit(main())
