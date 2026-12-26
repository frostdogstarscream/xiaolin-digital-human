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


def register():
    buf = io.StringIO()
    rows = plan()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def pack(card, clip, dest):
    root = HERE.parents[2]
    gateway = root / 'avatar-2d/experiments/qwen-realtime-v2'
    paths = {'card.mp4': card, 'year.pcm': clip, LOCK: root/'docs'/LOCK,
             'encoder50.py': gateway.parent/'presenter-50fps/encoder50.py'}
    for name in FILES:
        paths.setdefault(name, (gateway if name in kit.GATEWAY else HERE)/name)
    kit.check(paths[LOCK].read_text('utf8') == register(), 'Wrong plan')
    pins = {name: kit.fingerprint(paths[name]) for name in sorted(paths)}
    kit.check(kit.MEDIA.items() <= pins.items(), 'Unknown calibration file')
    with ZipFile(dest, 'x', ZIP_DEFLATED, compresslevel=6) as z:
        for name in pins:
            z.write(paths[name], name)
        z.writestr('pins.json', json.dumps(pins, sort_keys=True))
    return pins


def verified(root=HERE):
    pins = json.loads((root/'pins.json').read_bytes())
    kit.check(set(pins) == FILES and kit.MEDIA.items() <= pins.items(), 'Incomplete kit')
    kit.check((root/LOCK).read_text('utf8') == register(), 'Unregistered plan')
    for name in pins:
        kit.check((root/name).is_file() and not (root/name).is_symlink()
                  and kit.fingerprint(root/name) == pins[name], 'Changed component')
    return pins


def worker(item):
    import rtc_lab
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


def execute(slot):
    pins = verified()
    item, = (p for p in plan() if p['slot'] == slot)
    hardware = kit.gpu()
    start = time.time()
    try:
        run = subprocess.run([sys.executable, '-B', '-X', 'utf8', __file__, 'worker', slot],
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
    subs = parser.add_subparsers(dest='action', required=True)
    packer = subs.add_parser('pack')
    for key in ('card', 'clip', 'dest'):
        packer.add_argument(key, type=Path)
    for op in ('worker', 'run'):
        sub = subs.add_parser(op)
        sub.add_argument('slot', choices=[x['slot'] for x in plan()])
        if op == 'run':
            sub.add_argument('folder', type=Path)
    args = parser.parse_args()
    if args.action == 'pack':
        pack(args.card, args.clip, args.dest)
        return 0
    if args.action == 'worker':
        return worker(next(x for x in plan() if x['slot'] == args.slot))
    path = args.folder/(args.slot+'.json')
    if path.exists():
        raise FileExistsError(path.name)
    result = execute(args.slot)
    with path.open('x', encoding='utf8') as f:
        json.dump(result, f, separators=(',', ':'), allow_nan=False)
    return result['rc']


if __name__ == '__main__':
    sys.exit(main())
